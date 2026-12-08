"""PowerShell command execution module with timeout cap and safety guardrails."""

from __future__ import annotations

from typing import Any

from ..config import GatewayConfig
from ..executor import run_command
from ..security import check_command_safety
from . import ToolDefinition, ToolRegistry


def register_shell_tools(registry: ToolRegistry, cfg: GatewayConfig) -> None:
    def run_powershell(args: dict[str, Any]) -> str:
        command = args["command"]
        timeout = args.get("timeout")
        check_command_safety(cfg, command)
        result = run_command(cfg, command, timeout=int(timeout) if timeout is not None else None)
        return result.format_output()

    registry.register(
        ToolDefinition(
            name="run_powershell",
            description=(
                "Execute a PowerShell command in the workspace (local or over SSH relay) "
                "with UTF-8 output and dangerous-command guardrails."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "command": {"type": "string", "description": "PowerShell command to run."},
                    "timeout": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": cfg.server.max_command_timeout_sec,
                        "default": cfg.server.default_command_timeout_sec,
                        "description": "Timeout in seconds.",
                    },
                },
                "required": ["command"],
            },
            handler=run_powershell,
            mutating=True,
        )
    )
