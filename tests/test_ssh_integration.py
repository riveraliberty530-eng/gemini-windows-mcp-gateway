"""Opt-in integration test against a REAL Windows OpenSSH server.

Runs only when MCP_IT_SSH_HOST is set. Required env:
  MCP_IT_SSH_HOST, MCP_IT_SSH_USER, MCP_IT_WORKSPACE (an EMPTY scratch dir on the Windows host)
Optional env:
  MCP_IT_SSH_PORT, MCP_IT_SSH_KEY_PATH, MCP_IT_SSH_KNOWN_HOSTS, MCP_IT_SSH_COMMAND, MCP_IT_SFTP_COMMAND
"""

from __future__ import annotations

import json
import os
import time
import unittest

from gemini_mcp_gateway.config import GatewayConfig
from gemini_mcp_gateway.protocol import MCPDispatcher

ENABLED = bool(os.environ.get("MCP_IT_SSH_HOST"))


def _call(d: MCPDispatcher, name: str, args: dict) -> dict:
    r = d.handle_message({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": args}})
    return r.get("result", r)


def _text(res: dict) -> str:
    return res["content"][0]["text"]


@unittest.skipUnless(ENABLED, "set MCP_IT_SSH_HOST to run real-sshd integration tests")
class TestRealSSH(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cfg = GatewayConfig()
        cfg.execution.mode = "ssh"
        cfg.execution.ssh_host = os.environ["MCP_IT_SSH_HOST"]
        cfg.execution.ssh_user = os.environ["MCP_IT_SSH_USER"]
        cfg.execution.ssh_port = int(os.environ.get("MCP_IT_SSH_PORT", "22"))
        cfg.execution.ssh_key_path = os.environ.get("MCP_IT_SSH_KEY_PATH", "")
        cfg.execution.ssh_known_hosts_path = os.environ.get("MCP_IT_SSH_KNOWN_HOSTS", "")
        cfg.execution.ssh_command = os.environ.get("MCP_IT_SSH_COMMAND", "ssh")
        cfg.execution.sftp_command = os.environ.get("MCP_IT_SFTP_COMMAND", "sftp")
        cfg.workspace.root = os.environ["MCP_IT_WORKSPACE"]
        cfg.modules.shell_exec = True
        cfg.modules.background_jobs = True
        cfg.execution.dangerous_command_guard = False
        cls.cfg = cfg
        cls.d = MCPDispatcher(cfg)

    def test_01_large_payload_roundtrip(self) -> None:
        for size in (5_000, 200_000):
            content = "UNIQUE-HEAD\n" + ("中文-payload-" * (size // 12 + 1))[:size]
            w = _call(self.d, "write_file", {"path": f"big_{size}.txt", "content": content})
            self.assertFalse(w["isError"], _text(w))
            r = _call(self.d, "read_file", {"path": f"big_{size}.txt"})
            self.assertEqual(_text(r), content)
        e = _call(self.d, "edit_file", {"path": "big_5000.txt", "old_string": "UNIQUE-HEAD", "new_string": "EDITED"})
        self.assertFalse(e["isError"], _text(e))
        self.assertIn("backup: _backups/", _text(e))
        self.assertNotIn(self.cfg.workspace.root, _text(e))
        ls = _call(self.d, "list_dir", {"path": "."})
        self.assertIn("big_200000.txt", _text(ls))

    def test_02_junction_escape_blocked(self) -> None:
        r = _call(
            self.d,
            "run_powershell",
            {"command": "$o = Join-Path $env:TEMP ('gw-it-out-' + [guid]::NewGuid().ToString('N')); "
                        "New-Item -ItemType Directory $o | Out-Null; Set-Content (Join-Path $o 'secret.txt') 'OUTSIDE-SECRET'; "
                        f"cmd /c mklink /J \"{self.cfg.workspace.root}\\jn\" \"$o\" | Out-Null; $o"},
        )
        self.assertFalse(r["isError"], _text(r))
        outside = _text(r).splitlines()[-1].strip()
        try:
            res = _call(self.d, "read_file", {"path": "jn/secret.txt"})
            self.assertTrue(res["isError"], _text(res))
            self.assertNotIn("OUTSIDE-SECRET", _text(res))
            w = _call(self.d, "write_file", {"path": "jn/new.txt", "content": "x"})
            self.assertTrue(w["isError"])
        finally:
            _call(self.d, "run_powershell", {"command": f"cmd /c rmdir \"{self.cfg.workspace.root}\\jn\"; "
                                                        f"Remove-Item -LiteralPath '{outside}' -Recurse -Force"})

    def test_03_background_job_survives_session(self) -> None:
        start = _call(self.d, "start_background_job",
                      {"name": "it-sleep", "command": "Write-Output 'begin'; Start-Sleep -Seconds 25; Write-Output '完成'; exit 3"})
        self.assertFalse(start["isError"], _text(start))
        info = json.loads(_text(start))
        self.assertNotIn("\\", info["log_file"])
        time.sleep(2)  # the SSH session that launched it is long closed by now
        st = json.loads(_text(_call(self.d, "get_job_status", {"job_id": info["job_id"]})))
        self.assertEqual(st["state"], "running", st)
        for _ in range(60):
            st = json.loads(_text(_call(self.d, "get_job_status", {"job_id": info["job_id"]})))
            if st["state"] != "running":
                break
            time.sleep(1)
        self.assertEqual(st["state"], "exited")
        self.assertEqual(st["exit_code"], 3)
        log = _text(_call(self.d, "read_job_log", {"job_id": info["job_id"]}))
        self.assertIn("begin", log)
        self.assertIn("完成", log)

    def test_04_stop_job(self) -> None:
        start = json.loads(_text(_call(self.d, "start_background_job", {"name": "it-stop", "command": "Start-Sleep -Seconds 120"})))
        time.sleep(3)
        st = json.loads(_text(_call(self.d, "stop_background_job", {"job_id": start["job_id"]})))
        self.assertEqual(st["state"], "stopped", st)

    def test_05_shell_exit_code_and_timeout(self) -> None:
        r = _call(self.d, "run_powershell", {"command": "Write-Output 'hi'; exit 7"})
        self.assertTrue(_text(r).startswith("exit=7"), _text(r))
        t0 = time.time()
        r = _call(self.d, "run_powershell", {"command": "Start-Sleep -Seconds 30", "timeout": 3})
        self.assertIn("status=timed_out", _text(r))
        self.assertLess(time.time() - t0, 20)


if __name__ == "__main__":
    unittest.main()
