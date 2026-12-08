"""CLI entrypoint for Gemini Windows MCP Gateway."""

from __future__ import annotations

import argparse
import sys

from . import __version__
from .config import load_config
from .transport_http import run_http_server
from .transport_stdio import run_stdio_server


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="gemini-mcp-gateway",
        description="Modular MCP gateway connecting Gemini Web and local MCP clients to a Windows workstation.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument(
        "--transport",
        choices=["http", "stdio"],
        default="http",
        help="MCP transport mode: 'http' (Streamable HTTP /mcp) or 'stdio' (local desktop clients).",
    )
    parser.add_argument("--config", help="Path to JSON config file (e.g., config.json).")
    parser.add_argument("--env-file", help="Path to .env file.")
    parser.add_argument("--host", help="Override HTTP listen host.")
    parser.add_argument("--port", type=int, help="Override HTTP listen port.")
    parser.add_argument("--read-only", action="store_true", help="Disable all mutating tools and shell execution.")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    cfg = load_config(config_path=args.config, env_file=args.env_file)

    if args.host:
        cfg.server.host = args.host
    if args.port:
        cfg.server.port = args.port
    if args.read_only:
        cfg.server.read_only = True

    try:
        if args.transport == "stdio":
            run_stdio_server(cfg)
        else:
            run_http_server(cfg)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
