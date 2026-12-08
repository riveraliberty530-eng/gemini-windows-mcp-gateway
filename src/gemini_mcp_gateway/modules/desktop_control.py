"""Optional desktop automation module (AX accessibility tree & GUI pixel input).

Disabled by default (modules.desktop_automation = false). When enabled, forwards
structured JSON actions to a user-configured local or remote (SSH) desktop driver CLI.
"""

from __future__ import annotations

import base64
import json
import shlex
import subprocess
from typing import Any

from ..config import GatewayConfig
from ..executor import run_command
from ..security import sanitize_message
from . import ToolDefinition, ToolRegistry


def split_driver_command(command: str) -> list[str]:
    """Split a driver command line without eating the backslashes of Windows paths."""
    parts = shlex.split(command, posix=False)
    return [p[1:-1] if len(p) >= 2 and p[0] == p[-1] and p[0] in "\"'" else p for p in parts]


def _invoke_driver(cfg: GatewayConfig, channel: str, payload: dict[str, Any]) -> str:
    driver_cmd = cfg.modules.desktop_driver_command.strip()
    if not driver_cmd:
        raise RuntimeError(
            "Desktop automation is enabled, but modules.desktop_driver_command is not configured. "
            "See docs/desktop-automation.md to connect a Windows UIA/GUI driver."
        )

    payload_json = json.dumps(payload, ensure_ascii=False)
    if cfg.execution.mode == "ssh":
        req_b64 = base64.b64encode(
            json.dumps({"cmd": split_driver_command(driver_cmd), "channel": channel, "stdin": payload_json}).encode("utf-8")
        ).decode("ascii")
        ps = f"""
$ErrorActionPreference = 'Stop'
$req = [System.Text.Encoding]::UTF8.GetString([System.Convert]::FromBase64String('{req_b64}')) | ConvertFrom-Json
$exe = $req.cmd[0]
$argsList = @()
if ($req.cmd.Length -gt 1) {{ $argsList += $req.cmd[1..($req.cmd.Length - 1)] }}
$argsList += $req.channel
$req.stdin | & $exe @argsList
if ($LASTEXITCODE -ne 0) {{ exit $LASTEXITCODE }}
"""
        res = run_command(cfg, ps, timeout=60)
        if res.exit_code != 0:
            raise RuntimeError(f"Remote desktop driver failed (exit={res.exit_code}): {sanitize_message(cfg, res.stderr.strip())}")
        return res.stdout.strip()

    cmd = [*split_driver_command(driver_cmd), channel]
    completed = subprocess.run(
        cmd,
        input=payload_json,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
    )
    if completed.returncode != 0:
        raise RuntimeError(f"Desktop driver failed (exit={completed.returncode}): {completed.stderr.strip()}")
    return completed.stdout.strip()


def register_desktop_tools(registry: ToolRegistry, cfg: GatewayConfig) -> None:
    registry.register(
        ToolDefinition(
            name="desktop_ax",
            description=(
                "[Optional Module] Inspect or interact with Windows application UI Accessibility trees "
                "(apps / observe / find / act). Confirm with the user before triggering desktop input."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "mode": {"type": "string", "enum": ["apps", "observe", "find", "act"]},
                    "window_ref": {"type": "string"},
                    "query": {"type": "object"},
                    "actions": {"type": "array", "items": {"type": "object"}},
                },
                "required": ["mode"],
            },
            handler=lambda args: _invoke_driver(cfg, "ax", args),
            mutating=True,
        )
    )
    registry.register(
        ToolDefinition(
            name="desktop_gui",
            description=(
                "[Optional Module] Capture full-desktop screenshots or send pixel mouse/keyboard actions. "
                "Confirm with the user before taking over mouse or keyboard."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "actions": {"type": "array", "items": {"type": "object"}},
                    "settle_ms": {"type": "integer", "default": 300},
                },
                "required": ["actions"],
            },
            handler=lambda args: _invoke_driver(cfg, "gui", args),
            mutating=True,
        )
    )
