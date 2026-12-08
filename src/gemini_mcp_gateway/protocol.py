"""Standard MCP JSON-RPC 2.0 request dispatcher (Streamable HTTP & stdio)."""

from __future__ import annotations

from json import JSONDecodeError as json_errors
from typing import Any

from . import __version__
from .config import GatewayConfig
from .modules import ToolRegistry, build_registry
from .security import SecurityError, sanitize_message

# Newest first. The server answers with the client's version when it is one of these,
# otherwise with the newest one it supports (per the MCP lifecycle spec).
SUPPORTED_PROTOCOL_VERSIONS = ("2025-06-18", "2025-03-26", "2024-11-05")
SUPPORTED_PROTOCOL_VERSION = SUPPORTED_PROTOCOL_VERSIONS[0]


class MCPDispatcher:
    def __init__(self, cfg: GatewayConfig, registry: ToolRegistry | None = None) -> None:
        self.cfg = cfg
        self.registry = registry or build_registry(cfg)

    def handle_message(self, payload: Any) -> Any | None:
        """Handle a single JSON-RPC 2.0 message or batch."""
        if isinstance(payload, list):
            responses = []
            for item in payload:
                resp = self._handle_single(item)
                if resp is not None:
                    responses.append(resp)
            return responses if responses else None
        if isinstance(payload, dict):
            return self._handle_single(payload)
        return self._error(None, -32600, "Invalid Request: expected JSON object or array.")

    def _handle_single(self, req: Any) -> dict[str, Any] | None:
        if not isinstance(req, dict) or req.get("jsonrpc") != "2.0" or "method" not in req:
            return self._error(
                req.get("id") if isinstance(req, dict) else None,
                -32600,
                "Invalid JSON-RPC 2.0 request.",
            )

        req_id = req.get("id")
        method = req["method"]
        params = req.get("params") or {}
        if not isinstance(params, dict):
            return self._error(req_id, -32602, "Invalid params: expected an object.")

        # Notifications (no id) never get a response body.
        if "id" not in req:
            return None

        try:
            if method == "initialize":
                client_version = params.get("protocolVersion")
                negotiated = client_version if client_version in SUPPORTED_PROTOCOL_VERSIONS else SUPPORTED_PROTOCOL_VERSION
                return self._result(
                    req_id,
                    {
                        "protocolVersion": negotiated,
                        "capabilities": {
                            "tools": {"listChanged": False},
                        },
                        "serverInfo": {
                            "name": self.cfg.server.server_name,
                            "version": __version__,
                        },
                    },
                )
            if method == "ping":
                return self._result(req_id, {})
            if method == "tools/list":
                return self._result(req_id, {"tools": self.registry.list_tools()})
            if method == "resources/list":
                return self._result(req_id, {"resources": []})
            if method == "prompts/list":
                return self._result(req_id, {"prompts": []})
            if method == "tools/call":
                tool_name = params.get("name")
                arguments = params.get("arguments") or {}
                if not isinstance(tool_name, str) or not isinstance(arguments, dict):
                    return self._error(req_id, -32602, "Invalid params: expected name (str) and arguments (dict).")
                return self._execute_tool(req_id, tool_name, arguments)

            return self._error(req_id, -32601, f"Method not found: {method}")
        except Exception as exc:  # pragma: no cover - defensive fallback without leaking tracebacks
            return self._error(req_id, -32603, f"Internal error: {type(exc).__name__}")

    def _execute_tool(self, req_id: Any, tool_name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        if not self.registry.has_tool(tool_name):
            return self._error(req_id, -32602, f"Unknown or disabled tool: {tool_name}")
        try:
            output = self.registry.call_tool(tool_name, arguments)
            text = output if isinstance(output, str) else str(output)
            return self._result(
                req_id,
                {
                    "content": [{"type": "text", "text": text}],
                    "isError": False,
                },
            )
        except KeyError as exc:
            # A missing required argument inside a tool handler.
            return self._tool_error(req_id, f"Missing required argument: {exc.args[0] if exc.args else exc}")
        except (SecurityError, OSError, ValueError, RuntimeError, TypeError, json_errors) as exc:
            return self._tool_error(req_id, f"Error: {exc}")
        except Exception as exc:  # noqa: BLE001 - never leak tracebacks to the model
            return self._tool_error(req_id, f"Error: {type(exc).__name__}")

    def _tool_error(self, req_id: Any, text: str) -> dict[str, Any]:
        return self._result(
            req_id,
            {"content": [{"type": "text", "text": sanitize_message(self.cfg, text)}], "isError": True},
        )

    @staticmethod
    def _result(req_id: Any, result: dict[str, Any]) -> dict[str, Any]:
        return {"jsonrpc": "2.0", "id": req_id, "result": result}

    @staticmethod
    def _error(req_id: Any, code: int, message: str) -> dict[str, Any]:
        return {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}}
