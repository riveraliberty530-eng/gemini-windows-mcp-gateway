"""Streamable HTTP (/mcp) transport for Gemini Web custom connectors and other remote clients.

Stateless server: every POST carries one JSON-RPC message (or batch) and gets a JSON reply.
No Mcp-Session-Id is issued, GET /mcp (server-initiated SSE stream) answers 405, and DELETE
(session termination) answers 405, as the Streamable HTTP spec allows for stateless servers.

Authentication (mandatory, there is no "auth off" mode):
  * ``Authorization: Bearer <token>`` header, or
  * the token as the last path segment: ``POST {mcp_path}/<token>`` for clients that cannot
    send custom headers. Disable reverse-proxy access logs when you use this form.
"""

from __future__ import annotations

import json
import threading
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import urlparse

from .config import GatewayConfig
from .protocol import SUPPORTED_PROTOCOL_VERSIONS, MCPDispatcher
from .security import tokens_equal, validate_http_auth_token, verify_bearer_token

HANDLER_SOCKET_TIMEOUT_SEC = 30


class _BoundedThreadingHTTPServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, server_address, handler, max_concurrent: int) -> None:
        super().__init__(server_address, handler)
        self._slots = threading.BoundedSemaphore(max(1, max_concurrent))

    def process_request(self, request, client_address):  # type: ignore[override]
        if not self._slots.acquire(blocking=False):
            try:
                request.sendall(
                    b"HTTP/1.1 503 Service Unavailable\r\nContent-Length: 0\r\nConnection: close\r\nRetry-After: 2\r\n\r\n"
                )
            except OSError:
                pass
            self.shutdown_request(request)
            return
        super().process_request(request, client_address)

    def process_request_thread(self, request, client_address):  # type: ignore[override]
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._slots.release()


def make_http_server(cfg: GatewayConfig, dispatcher: MCPDispatcher | None = None) -> ThreadingHTTPServer:
    """Create a ThreadingHTTPServer serving Streamable HTTP MCP on cfg.server.mcp_path."""
    validate_http_auth_token(cfg.server.auth_token)

    active_dispatcher = dispatcher or MCPDispatcher(cfg)
    mcp_path = cfg.server.mcp_path.rstrip("/") or "/mcp"
    token = cfg.server.auth_token.strip()
    allowed_origins = {o.rstrip("/").lower() for o in (cfg.server.allowed_origins or [])}
    max_body = cfg.max_http_body_bytes

    class MCPRequestHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        timeout = HANDLER_SOCKET_TIMEOUT_SEC  # slow-loris protection
        server_version = "mcp-gateway"
        sys_version = ""

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            # Suppress request logging: URLs may contain the path token.
            pass

        def _send_json(self, status: int, body: Any, extra_headers: dict[str, str] | None = None) -> None:
            raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            if extra_headers:
                for k, v in extra_headers.items():
                    self.send_header(k, v)
            self.end_headers()
            self.wfile.write(raw)

        def _send_empty(self, status: int, extra_headers: dict[str, str] | None = None) -> None:
            self.send_response(status)
            self.send_header("Content-Length", "0")
            if extra_headers:
                for k, v in extra_headers.items():
                    self.send_header(k, v)
            self.end_headers()

        def _route(self) -> tuple[bool, bool]:
            """Return (is_mcp_endpoint, authenticated_by_path_token)."""
            path = urlparse(self.path).path.rstrip("/") or "/"
            if path == mcp_path:
                return True, False
            prefix = mcp_path + "/"
            if path.startswith(prefix):
                candidate = path[len(prefix):]
                if "/" not in candidate and tokens_equal(token, candidate):
                    return True, True
            return False, False

        def _origin_ok(self) -> bool:
            origin = self.headers.get("Origin")
            if origin is None:
                return True
            if origin.rstrip("/").lower() in allowed_origins:
                return True
            self._send_json(HTTPStatus.FORBIDDEN, {"error": "Origin not allowed"})
            return False

        def _check_auth(self, path_authed: bool) -> bool:
            if path_authed or verify_bearer_token(token, self.headers.get("Authorization")):
                return True
            self._send_json(
                HTTPStatus.UNAUTHORIZED,
                {"error": "Unauthorized"},
                extra_headers={"WWW-Authenticate": 'Bearer realm="mcp"'},
            )
            return False

        def do_GET(self) -> None:  # noqa: N802
            path = urlparse(self.path).path.rstrip("/") or "/"
            if path == "/health":
                self._send_json(HTTPStatus.OK, {"status": "ok"})
                return
            is_mcp, _ = self._route()
            if is_mcp:
                # No server-initiated SSE stream on this stateless server.
                self._send_empty(HTTPStatus.METHOD_NOT_ALLOWED, {"Allow": "POST"})
                return
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "Not Found"})

        def do_DELETE(self) -> None:  # noqa: N802
            is_mcp, _ = self._route()
            if not is_mcp:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "Not Found"})
                return
            self._send_empty(HTTPStatus.METHOD_NOT_ALLOWED, {"Allow": "POST"})

        def do_OPTIONS(self) -> None:  # noqa: N802
            # No CORS headers are emitted, so browsers cannot call the endpoint cross-origin.
            self._send_empty(HTTPStatus.NO_CONTENT, {"Allow": "POST, OPTIONS"})

        def do_POST(self) -> None:  # noqa: N802
            is_mcp, path_authed = self._route()
            if not is_mcp:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "Not Found"})
                return
            if not self._origin_ok() or not self._check_auth(path_authed):
                return

            ctype = (self.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
            if ctype != "application/json":
                self._send_json(HTTPStatus.UNSUPPORTED_MEDIA_TYPE, {"error": "Content-Type must be application/json"})
                return

            proto = self.headers.get("MCP-Protocol-Version")
            if proto and proto not in SUPPORTED_PROTOCOL_VERSIONS:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": f"Unsupported MCP-Protocol-Version: {proto}"})
                return

            if self.headers.get("Transfer-Encoding", "").lower() == "chunked":
                self._send_json(HTTPStatus.LENGTH_REQUIRED, {"error": "Content-Length required"})
                return
            try:
                content_length = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid Content-Length header"})
                return
            if content_length < 0 or content_length > max_body:
                self._send_json(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, {"error": "Request body too large"})
                return

            raw_body = self.rfile.read(content_length) if content_length > 0 else b""
            try:
                payload = json.loads(raw_body.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                self._send_json(
                    HTTPStatus.BAD_REQUEST,
                    {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}},
                )
                return

            response = active_dispatcher.handle_message(payload)
            if response is None:
                self._send_empty(HTTPStatus.ACCEPTED)
                return
            self._send_json(HTTPStatus.OK, response)

    return _BoundedThreadingHTTPServer(
        (cfg.server.host, cfg.server.port), MCPRequestHandler, cfg.server.max_concurrent_requests
    )


def run_http_server(cfg: GatewayConfig) -> None:
    if cfg.execution.mode != "ssh":
        cfg.workspace_root_path.mkdir(parents=True, exist_ok=True)
    server = make_http_server(cfg)
    host, port = server.server_address[:2]
    print(
        f"[{cfg.server.server_name}] Streamable HTTP MCP listening on http://{host}:{port}{cfg.server.mcp_path} "
        f"(mode={cfg.execution.mode}, read_only={cfg.server.read_only}, "
        f"shell_exec={cfg.modules.shell_exec}, background_jobs={cfg.modules.background_jobs})",
        flush=True,
    )
    if cfg.server.host not in ("127.0.0.1", "::1", "localhost"):
        print(
            f"[{cfg.server.server_name}] WARNING: listening on {cfg.server.host}. Prefer 127.0.0.1 behind an HTTPS "
            "reverse proxy or tunnel.",
            flush=True,
        )
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
