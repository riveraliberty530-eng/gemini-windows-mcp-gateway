"""Tool registry and modular registration helpers."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable

from ..config import GatewayConfig

ToolHandler = Callable[[dict[str, Any]], Any]


@dataclass
class ToolDefinition:
    name: str
    description: str
    input_schema: dict[str, Any]
    handler: ToolHandler
    mutating: bool = False


class ToolRegistry:
    def __init__(self, cfg: GatewayConfig) -> None:
        self.cfg = cfg
        self._tools: dict[str, ToolDefinition] = {}

    def register(self, tool: ToolDefinition) -> None:
        if self.cfg.server.read_only and tool.mutating:
            return
        self._tools[tool.name] = tool

    def list_tools(self) -> list[dict[str, Any]]:
        return [
            {
                "name": t.name,
                "description": t.description,
                "inputSchema": t.input_schema,
            }
            for t in self._tools.values()
        ]

    def has_tool(self, name: str) -> bool:
        return name in self._tools

    def call_tool(self, name: str, arguments: dict[str, Any]) -> Any:
        if name not in self._tools:
            raise KeyError(f"Unknown or disabled tool: {name}")
        return self._tools[name].handler(arguments)


def build_registry(cfg: GatewayConfig) -> ToolRegistry:
    """Build a tool registry according to enabled capability switches in cfg.modules."""
    from .background_jobs import register_background_job_tools
    from .desktop_control import register_desktop_tools
    from .shell_exec import register_shell_tools
    from .workspace_fs import register_workspace_fs_tools

    registry = ToolRegistry(cfg)
    if cfg.modules.workspace_fs:
        register_workspace_fs_tools(registry, cfg)
    if cfg.modules.shell_exec:
        register_shell_tools(registry, cfg)
    if cfg.modules.background_jobs:
        register_background_job_tools(registry, cfg)
    if cfg.modules.desktop_automation:
        register_desktop_tools(registry, cfg)
    return registry
