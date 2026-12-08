"""Standard stdio JSON-RPC 2.0 transport for local MCP clients (Claude Desktop, Cursor, Codex, etc.)."""

from __future__ import annotations

import json
import sys
from typing import TextIO

from .config import GatewayConfig
from .protocol import MCPDispatcher


def run_stdio_server(
    cfg: GatewayConfig,
    stdin: TextIO | None = None,
    stdout: TextIO | None = None,
) -> None:
    if cfg.execution.mode != "ssh":
        cfg.workspace_root_path.mkdir(parents=True, exist_ok=True)
    dispatcher = MCPDispatcher(cfg)
    in_stream = stdin or sys.stdin
    out_stream = stdout or sys.stdout

    for line in in_stream:
        raw = line.strip()
        if not raw:
            continue
        try:
            payload = json.loads(raw)
        except json.JSONDecodeError:
            err = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}}
            out_stream.write(json.dumps(err, ensure_ascii=False) + "\n")
            out_stream.flush()
            continue

        response = dispatcher.handle_message(payload)
        if response is not None:
            out_stream.write(json.dumps(response, ensure_ascii=False) + "\n")
            out_stream.flush()
