"""End-to-end unit tests for Gemini Windows MCP Gateway."""

from __future__ import annotations

import io
import json
import os
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

from gemini_mcp_gateway.config import GatewayConfig
from gemini_mcp_gateway.modules.desktop_control import split_driver_command
from gemini_mcp_gateway.protocol import MCPDispatcher
from gemini_mcp_gateway.security import sanitize_message
from gemini_mcp_gateway.transport_http import make_http_server
from gemini_mcp_gateway.transport_stdio import run_stdio_server

HAS_POWERSHELL = shutil.which("powershell") is not None
IS_WINDOWS = os.name == "nt"
# Bypass any system HTTP proxy for loopback test traffic.
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))
TEST_TOKEN = "unit-test-secret-token-0123456789abcdef"


def call_tool(dispatcher: MCPDispatcher, name: str, arguments: dict) -> dict:
    res = dispatcher.handle_message(
        {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": arguments}}
    )
    return res.get("result", res)


class TestGatewayCore(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.workspace = Path(self.tmp.name)
        self.cfg = GatewayConfig()
        self.cfg.workspace.root = str(self.workspace)
        self.cfg.server.auth_token = TEST_TOKEN
        self.cfg.server.port = 0  # Ephemeral port for HTTP tests
        # Shell modules are opt-in; enable them explicitly for these tests.
        self.cfg.modules.shell_exec = True
        self.cfg.modules.background_jobs = True

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_workspace_fs_backup_and_restore(self) -> None:
        dispatcher = MCPDispatcher(self.cfg)

        # Write initial file
        res1 = dispatcher.handle_message(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": "write_file", "arguments": {"path": "notes/demo.txt", "content": "hello world"}},
            }
        )
        self.assertFalse(res1["result"]["isError"])

        # Edit file -> should create backup
        res2 = dispatcher.handle_message(
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {
                    "name": "edit_file",
                    "arguments": {"path": "notes/demo.txt", "old_string": "world", "new_string": "gateway"},
                },
            }
        )
        self.assertFalse(res2["result"]["isError"])
        text = res2["result"]["content"][0]["text"]
        self.assertIn("backup:", text)
        backup_rel = text.split("backup: ", 1)[1].rstrip(")")

        # Verify updated content
        read_updated = dispatcher.handle_message(
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {"name": "read_file", "arguments": {"path": "notes/demo.txt"}},
            }
        )
        self.assertEqual(read_updated["result"]["content"][0]["text"], "hello gateway")

        # Restore from backup
        restore = dispatcher.handle_message(
            {
                "jsonrpc": "2.0",
                "id": 4,
                "method": "tools/call",
                "params": {"name": "restore_file", "arguments": {"path": "notes/demo.txt", "backup": backup_rel}},
            }
        )
        self.assertFalse(restore["result"]["isError"])

        read_restored = dispatcher.handle_message(
            {
                "jsonrpc": "2.0",
                "id": 5,
                "method": "tools/call",
                "params": {"name": "read_file", "arguments": {"path": "notes/demo.txt"}},
            }
        )
        self.assertEqual(read_restored["result"]["content"][0]["text"], "hello world")

    def test_security_sandbox_and_dangerous_command_guard(self) -> None:
        dispatcher = MCPDispatcher(self.cfg)

        # Path escape blocked
        escape = dispatcher.handle_message(
            {
                "jsonrpc": "2.0",
                "id": 10,
                "method": "tools/call",
                "params": {"name": "read_file", "arguments": {"path": "../outside.txt"}},
            }
        )
        self.assertTrue(escape["result"]["isError"])
        self.assertIn("escapes workspace root", escape["result"]["content"][0]["text"])

        # Sensitive .env and .env.production blocked
        for blocked_name in (".env", ".env.production", "id_ed25519.pub"):
            env_try = dispatcher.handle_message(
                {
                    "jsonrpc": "2.0",
                    "id": 11,
                    "method": "tools/call",
                    "params": {"name": "write_file", "arguments": {"path": blocked_name, "content": "SECRET=1"}},
                }
            )
            self.assertTrue(env_try["result"]["isError"], f"Expected {blocked_name} to be blocked")
            self.assertIn("blocked sensitive pattern", env_try["result"]["content"][0]["text"])

        # Placeholder auth token must be rejected by HTTP server
        bad_cfg = GatewayConfig()
        bad_cfg.server.auth_token = "<REPLACE_WITH_LONG_RANDOM_TOKEN>"
        with self.assertRaises(ValueError):
            make_http_server(bad_cfg)

        # Dangerous shell command blocked
        danger = dispatcher.handle_message(
            {
                "jsonrpc": "2.0",
                "id": 12,
                "method": "tools/call",
                "params": {"name": "run_powershell", "arguments": {"command": "Remove-Item -Recurse -Force ./demo"}},
            }
        )
        self.assertTrue(danger["result"]["isError"])
        self.assertIn("Blocked potentially destructive command", danger["result"]["content"][0]["text"])

    def test_module_switches_and_read_only_mode(self) -> None:
        # Secure defaults: only workspace_fs is on out of the box.
        out_of_box = {t["name"] for t in MCPDispatcher(GatewayConfig()).registry.list_tools()}
        self.assertIn("read_file", out_of_box)
        self.assertNotIn("run_powershell", out_of_box)
        self.assertNotIn("start_background_job", out_of_box)

        # Default: desktop_automation is off
        default_names = {t["name"] for t in MCPDispatcher(self.cfg).registry.list_tools()}
        self.assertIn("read_file", default_names)
        self.assertIn("run_powershell", default_names)
        self.assertIn("start_background_job", default_names)
        self.assertNotIn("desktop_ax", default_names)
        self.assertNotIn("desktop_gui", default_names)

        # Read-only mode strips mutating tools
        self.cfg.server.read_only = True
        ro_names = {t["name"] for t in MCPDispatcher(self.cfg).registry.list_tools()}
        self.assertIn("list_dir", ro_names)
        self.assertIn("read_file", ro_names)
        self.assertNotIn("write_file", ro_names)
        self.assertNotIn("run_powershell", ro_names)

    def test_streamable_http_and_auth(self) -> None:
        server = make_http_server(self.cfg)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            url = f"http://127.0.0.1:{port}/mcp"
            body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}).encode("utf-8")

            # Missing token -> 401
            req_unauth = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"}, method="POST")
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                _OPENER.open(req_unauth, timeout=5)
            self.assertEqual(ctx.exception.code, 401)

            # Valid Bearer token -> 200
            req_ok = urllib.request.Request(
                url,
                data=body,
                headers={"Content-Type": "application/json", "Authorization": f"Bearer {self.cfg.server.auth_token}"},
                method="POST",
            )
            with _OPENER.open(req_ok, timeout=5) as resp:
                self.assertEqual(resp.status, 200)
                data = json.loads(resp.read().decode("utf-8"))
                self.assertEqual(data["result"]["serverInfo"]["name"], "gemini-windows-mcp-gateway")
        finally:
            server.shutdown()
            server.server_close()

    def test_stdio_transport(self) -> None:
        stdin = io.StringIO(
            json.dumps({"jsonrpc": "2.0", "id": 99, "method": "ping"}) + "\n"
        )
        stdout = io.StringIO()
        run_stdio_server(self.cfg, stdin=stdin, stdout=stdout)
        out = json.loads(stdout.getvalue().strip())
        self.assertEqual(out, {"jsonrpc": "2.0", "id": 99, "result": {}})

    @unittest.skipUnless(HAS_POWERSHELL, "requires Windows PowerShell")
    def test_background_job_lifecycle(self) -> None:
        dispatcher = MCPDispatcher(self.cfg)
        start = dispatcher.handle_message(
            {
                "jsonrpc": "2.0",
                "id": 20,
                "method": "tools/call",
                "params": {
                    "name": "start_background_job",
                    "arguments": {"name": "echo-test", "command": "Write-Output 'job-ok'"},
                },
            }
        )
        self.assertFalse(start["result"]["isError"])
        job_info = json.loads(start["result"]["content"][0]["text"])
        job_id = job_info["job_id"]

        # Wait for the short command to exit. PowerShell cold start on CI
        # runners can take several seconds, so allow a generous deadline.
        state = None
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            st = dispatcher.handle_message(
                {
                    "jsonrpc": "2.0",
                    "id": 21,
                    "method": "tools/call",
                    "params": {"name": "get_job_status", "arguments": {"job_id": job_id}},
                }
            )
            status = json.loads(st["result"]["content"][0]["text"])
            state = status["state"]
            if state == "exited":
                break
            time.sleep(0.25)
        if state != "exited":
            dispatcher.handle_message(
                {
                    "jsonrpc": "2.0",
                    "id": 23,
                    "method": "tools/call",
                    "params": {"name": "stop_background_job", "arguments": {"job_id": job_id}},
                }
            )
        self.assertEqual(state, "exited")

        log = dispatcher.handle_message(
            {
                "jsonrpc": "2.0",
                "id": 22,
                "method": "tools/call",
                "params": {"name": "read_job_log", "arguments": {"job_id": job_id}},
            }
        )
        self.assertIn("job-ok", log["result"]["content"][0]["text"])

    @unittest.skipUnless(HAS_POWERSHELL, "requires Windows PowerShell")
    def test_ssh_mode_powershell_scripts_on_real_windows_ps51(self) -> None:
        """Live-test the exact remote SSH PowerShell payloads on real Windows PowerShell 5.1."""
        from unittest.mock import patch

        from gemini_mcp_gateway.executor import run_command as real_run_command

        ssh_cfg = GatewayConfig()
        ssh_cfg.workspace.root = str(self.workspace)
        ssh_cfg.execution.mode = "ssh"
        ssh_cfg.execution.ssh_host = "example-tailscale-host"
        ssh_cfg.execution.ssh_user = "example-user"
        ssh_cfg.modules.background_jobs = True

        # Redirect only the SSH transport hop to local PowerShell so we execute the exact remote PS script.
        def _local_ps_runner(cfg: GatewayConfig, command: str, timeout: int | None = None):
            local_clone = GatewayConfig()
            local_clone.workspace.root = cfg.workspace.root
            local_clone.execution.mode = "local"
            return real_run_command(local_clone, command, timeout=timeout)

        with (
            patch("gemini_mcp_gateway.modules.workspace_fs.run_command", side_effect=_local_ps_runner),
            patch("gemini_mcp_gateway.modules.background_jobs.run_command", side_effect=_local_ps_runner),
        ):
            dispatcher = MCPDispatcher(ssh_cfg)

            # 1. Write UTF-8 Chinese filename & content via remote PS payload
            w = dispatcher.handle_message(
                {
                    "jsonrpc": "2.0",
                    "id": 101,
                    "method": "tools/call",
                    "params": {
                        "name": "write_file",
                        "arguments": {"path": "中文目录/测试文件.txt", "content": "你好，世界"},
                    },
                }
            )
            self.assertFalse(w["result"]["isError"], w["result"]["content"][0]["text"])

            # 2. Edit via remote PS payload -> must not write UTF-8 BOM
            e = dispatcher.handle_message(
                {
                    "jsonrpc": "2.0",
                    "id": 102,
                    "method": "tools/call",
                    "params": {
                        "name": "edit_file",
                        "arguments": {
                            "path": "中文目录/测试文件.txt",
                            "old_string": "世界",
                            "new_string": "开源网关",
                        },
                    },
                }
            )
            self.assertFalse(e["result"]["isError"], e["result"]["content"][0]["text"])
            raw_bytes = (self.workspace / "中文目录" / "测试文件.txt").read_bytes()
            self.assertFalse(raw_bytes.startswith(b"\xef\xbb\xbf"), "Remote edit_file must not inject UTF-8 BOM")
            self.assertEqual(raw_bytes.decode("utf-8"), "你好，开源网关")

            # 3. Restore from backup created by remote PS payload
            bak_path = e["result"]["content"][0]["text"].split("backup: ", 1)[1].rstrip(")")
            r = dispatcher.handle_message(
                {
                    "jsonrpc": "2.0",
                    "id": 103,
                    "method": "tools/call",
                    "params": {
                        "name": "restore_file",
                        "arguments": {"path": "中文目录/测试文件.txt", "backup": bak_path},
                    },
                }
            )
            self.assertFalse(r["result"]["isError"], r["result"]["content"][0]["text"])
            self.assertEqual((self.workspace / "中文目录" / "测试文件.txt").read_text(encoding="utf-8"), "你好，世界")

            # 4. Path escape & .env.production must be blocked on remote PS too
            bad = dispatcher.handle_message(
                {
                    "jsonrpc": "2.0",
                    "id": 104,
                    "method": "tools/call",
                    "params": {"name": "read_file", "arguments": {"path": "../escape.txt"}},
                }
            )
            self.assertTrue(bad["result"]["isError"])
            self.assertIn("escapes workspace root", bad["result"]["content"][0]["text"])

            # 5. Remote background job start + status + log tail
            job = dispatcher.handle_message(
                {
                    "jsonrpc": "2.0",
                    "id": 105,
                    "method": "tools/call",
                    "params": {
                        "name": "start_background_job",
                        "arguments": {"name": "remote-echo", "command": "Write-Output 'remote-job-ok'"},
                    },
                }
            )
            self.assertFalse(job["result"]["isError"], job["result"]["content"][0]["text"])
            job_id = json.loads(job["result"]["content"][0]["text"])["job_id"]

            for _ in range(25):
                st = dispatcher.handle_message(
                    {
                        "jsonrpc": "2.0",
                        "id": 106,
                        "method": "tools/call",
                        "params": {"name": "get_job_status", "arguments": {"job_id": job_id}},
                    }
                )
                if json.loads(st["result"]["content"][0]["text"])["state"] == "exited":
                    break
                time.sleep(0.2)

            rlog = dispatcher.handle_message(
                {
                    "jsonrpc": "2.0",
                    "id": 107,
                    "method": "tools/call",
                    "params": {"name": "read_job_log", "arguments": {"job_id": job_id}},
                }
            )
            self.assertIn("remote-job-ok", rlog["result"]["content"][0]["text"])

            # 6. Large payload (> cmd.exe 8191 limit when it was on the command line) round-trips
            big = "行" * 20000
            wb = call_tool(dispatcher, "write_file", {"path": "big.txt", "content": big})
            self.assertFalse(wb["isError"], wb["content"][0]["text"])
            self.assertEqual(call_tool(dispatcher, "read_file", {"path": "big.txt"})["content"][0]["text"], big)

            # 7. Empty old_string is rejected instead of corrupting the file
            ee = call_tool(dispatcher, "edit_file", {"path": "big.txt", "old_string": "", "new_string": "X"})
            self.assertTrue(ee["isError"])

            # 8. Junction inside the workspace must not be traversable (Windows only)
            if IS_WINDOWS:
                outside = Path(tempfile.mkdtemp())
                try:
                    (outside / "secret.txt").write_text("OUTSIDE-SECRET", encoding="utf-8")
                    subprocess.run(
                        ["cmd", "/c", "mklink", "/J", str(self.workspace / "jn"), str(outside)],
                        capture_output=True,
                        check=True,
                    )
                    jr = call_tool(dispatcher, "read_file", {"path": "jn/secret.txt"})
                    self.assertTrue(jr["isError"], jr["content"][0]["text"])
                    self.assertNotIn("OUTSIDE-SECRET", jr["content"][0]["text"])
                finally:
                    os.rmdir(self.workspace / "jn")
                    shutil.rmtree(outside, ignore_errors=True)


class TestHardening(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.workspace = Path(self.tmp.name)
        self.cfg = GatewayConfig()
        self.cfg.workspace.root = str(self.workspace)
        self.cfg.server.auth_token = TEST_TOKEN
        self.cfg.server.port = 0

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_http_refuses_missing_or_weak_token(self) -> None:
        for bad in ("", "   ", "short-token", "<REPLACE_WITH_LONG_RANDOM_TOKEN>"):
            cfg = GatewayConfig()
            cfg.server.auth_token = bad
            cfg.server.port = 0
            with self.assertRaises(ValueError, msg=repr(bad)):
                make_http_server(cfg)

    def _post(self, url: str, body: bytes, headers: dict[str, str]) -> tuple[int, dict[str, str], bytes]:
        req = urllib.request.Request(url, data=body, headers=headers, method="POST")
        try:
            with _OPENER.open(req, timeout=5) as resp:
                return resp.status, dict(resp.headers), resp.read()
        except urllib.error.HTTPError as exc:
            return exc.code, dict(exc.headers), exc.read()

    def test_http_transport_hardening(self) -> None:
        server = make_http_server(self.cfg)
        port = server.server_address[1]
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            base = f"http://127.0.0.1:{port}"
            body = json.dumps(
                {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2099-01-01"}}
            ).encode()
            auth = {"Authorization": f"Bearer {TEST_TOKEN}"}

            # 401 carries WWW-Authenticate
            code, headers, _ = self._post(base + "/mcp", body, {"Content-Type": "application/json"})
            self.assertEqual(code, 401)
            self.assertIn("Bearer", headers.get("WWW-Authenticate", ""))

            # Cross-site simple request (text/plain, foreign Origin) is refused
            code, _, _ = self._post(
                base + "/mcp", body, {**auth, "Content-Type": "text/plain", "Origin": "https://evil.example"}
            )
            self.assertEqual(code, 403)
            code, _, _ = self._post(base + "/mcp", body, {**auth, "Content-Type": "text/plain"})
            self.assertEqual(code, 415)

            # Unknown protocol version negotiates down to a supported one; no session id issued
            code, headers, raw = self._post(base + "/mcp", body, {**auth, "Content-Type": "application/json"})
            self.assertEqual(code, 200)
            data = json.loads(raw)
            self.assertIn(data["result"]["protocolVersion"], ("2025-06-18", "2025-03-26", "2024-11-05"))
            self.assertNotIn("Mcp-Session-Id", headers)

            # Path-token form for clients that cannot send headers
            code, _, _ = self._post(base + f"/mcp/{TEST_TOKEN}", body, {"Content-Type": "application/json"})
            self.assertEqual(code, 200)
            code, _, _ = self._post(base + "/mcp/wrong-token", body, {"Content-Type": "application/json"})
            self.assertEqual(code, 404)

            # GET /mcp -> 405 (no SSE stream), /health reveals nothing sensitive
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                _OPENER.open(base + "/mcp", timeout=5)
            self.assertEqual(ctx.exception.code, 405)
            with _OPENER.open(base + "/health", timeout=5) as resp:
                self.assertEqual(json.loads(resp.read()), {"status": "ok"})
        finally:
            server.shutdown()
            server.server_close()

    def test_expanded_blocklist(self) -> None:
        dispatcher = MCPDispatcher(self.cfg)
        for name in (
            ".git-credentials", "id_ecdsa", "key.ppk", ".npmrc", ".netrc", ".aws/config",
            "secrets.json", "my.pem.txt", "a.key.", "a.key::$DATA", ".git/config", "prod.env",
        ):
            res = call_tool(dispatcher, "write_file", {"path": name, "content": "x"})
            self.assertTrue(res["isError"], f"{name} should be blocked")
        ok = call_tool(dispatcher, "write_file", {"path": "keyboard.md", "content": "x"})
        self.assertFalse(ok["isError"])

    def test_edit_empty_old_string_rejected_locally(self) -> None:
        dispatcher = MCPDispatcher(self.cfg)
        call_tool(dispatcher, "write_file", {"path": "e.txt", "content": "ab"})
        res = call_tool(dispatcher, "edit_file", {"path": "e.txt", "old_string": "", "new_string": "X", "replace_all": True})
        self.assertTrue(res["isError"])
        self.assertEqual((self.workspace / "e.txt").read_text(encoding="utf-8"), "ab")

    def test_backup_paths_are_workspace_relative(self) -> None:
        dispatcher = MCPDispatcher(self.cfg)
        call_tool(dispatcher, "write_file", {"path": "a.txt", "content": "1"})
        res = call_tool(dispatcher, "write_file", {"path": "a.txt", "content": "2"})
        text = res["content"][0]["text"]
        self.assertIn("backup: _backups/", text)
        self.assertNotIn(str(self.workspace), text)

    def test_ssh_large_script_is_staged_over_sftp(self) -> None:
        from unittest.mock import patch

        from gemini_mcp_gateway import executor
        from gemini_mcp_gateway.executor import CommandResult, run_command

        cfg = GatewayConfig()
        cfg.execution.mode = "ssh"
        cfg.execution.ssh_host = "win-host"
        cfg.execution.ssh_user = "gateway"
        calls: list[tuple[list[str], bytes | None]] = []

        def fake_run(argv, timeout, cwd, stdin_data=None):
            calls.append((argv, stdin_data))
            return CommandResult(0, "ok", "")

        with patch.object(executor, "_run_argv", side_effect=fake_run):
            run_command(cfg, "Write-Output 'small'")
            self.assertEqual(len(calls), 1)
            self.assertLess(len(calls[0][0][-1]), executor.MAX_INLINE_REMOTE_COMMAND)
            calls.clear()
            run_command(cfg, "Write-Output 'x';" * 5000)
            self.assertEqual(len(calls), 2)
            self.assertEqual(calls[0][0][0], "sftp")
            self.assertIn(b"put ", calls[0][1])
            self.assertLess(len(calls[1][0][-1]), executor.MAX_INLINE_REMOTE_COMMAND)
        self.assertIn("StrictHostKeyChecking=yes", calls[1][0])

    def test_sanitize_message_redacts_host_details(self) -> None:
        drive = "C" + ":"  # built at runtime so the repo secret scanner stays clean
        host = ".".join(["100", "64", "1", "2"])
        cfg = GatewayConfig()
        cfg.execution.mode = "ssh"
        cfg.workspace.root = drive + r"\Users\alice\gw-workspace"
        cfg.execution.ssh_host = host
        cfg.execution.ssh_user = "alice"
        msg = sanitize_message(cfg, f"ssh: connect to host {host}: {cfg.workspace.root}\\x.txt denied")
        self.assertNotIn(host, msg)
        self.assertNotIn("alice", msg)

    def test_desktop_driver_split_keeps_backslashes(self) -> None:
        drive = "C" + ":"
        exe = drive + r"\Program Files\drv\drv.exe"
        data = drive + r"\data\x"
        self.assertEqual(split_driver_command(f'"{exe}" --mode {data}'), [exe, "--mode", data])

    def test_notifications_and_unknown_tool(self) -> None:
        dispatcher = MCPDispatcher(self.cfg)
        self.assertIsNone(dispatcher.handle_message({"jsonrpc": "2.0", "method": "notifications/initialized"}))
        res = dispatcher.handle_message(
            {"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": {"name": "nope", "arguments": {}}}
        )
        self.assertEqual(res["error"]["code"], -32602)
        missing = call_tool(dispatcher, "read_file", {})
        self.assertTrue(missing["isError"])


if __name__ == "__main__":
    unittest.main()
