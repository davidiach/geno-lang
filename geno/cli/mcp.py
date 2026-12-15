"""``geno mcp`` — Model Context Protocol server over stdio."""

from __future__ import annotations

import sys


def start_mcp(root: str | None = None, read_only: bool = False) -> None:
    """Start the Geno MCP server over stdio."""
    from ..mcp_server import start_mcp_server

    try:
        start_mcp_server(root=root, read_only=read_only)
    except ValueError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        sys.exit(1)
