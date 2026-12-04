"""Command-line entry point: `tubekiroku [--transport stdio|http]`."""

from __future__ import annotations

import argparse
import os

from tubekiroku.server import create_server


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        prog="tubekiroku", description="Self-hosted YouTube transcript MCP server"
    )
    parser.add_argument(
        "--transport",
        choices=["stdio", "http"],
        default=os.environ.get("TUBEKIROKU_TRANSPORT", "stdio"),
        help="stdio for local clients (default), http for Streamable HTTP",
    )
    parser.add_argument("--host", default=os.environ.get("TUBEKIROKU_HOST", "127.0.0.1"))
    parser.add_argument("--port", type=int, default=int(os.environ.get("TUBEKIROKU_PORT", "8000")))
    args = parser.parse_args(argv)

    server = create_server()
    if args.transport == "stdio":
        server.run()
    else:
        server.run("streamable-http", host=args.host, port=args.port)
