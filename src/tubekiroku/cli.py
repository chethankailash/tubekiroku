"""Command-line entry point: `tubekiroku [--transport stdio|http]`."""

from __future__ import annotations

import argparse
import asyncio
import ipaddress
import logging
import os
import sys

from tubekiroku.app import App
from tubekiroku.config import Settings
from tubekiroku.server import create_server


def _is_loopback(host: str) -> bool:
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return host == "localhost"


def run_http(host: str, port: int, public_port: int | None) -> None:
    from mcp.server.transport_security import TransportSecuritySettings

    from tubekiroku.dashboard import Dashboard
    from tubekiroku.web import LocalGuard, PublicGuard, serve

    settings = Settings.from_env()
    app = App.build(settings)
    mcp = create_server(app)
    Dashboard(app, public_port).register(mcp)
    # Host checks are done per listener by LocalGuard; the SDK's own check would reject tunnel hosts.
    asgi = mcp.streamable_http_app(
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False), host=host
    )
    extra_hosts = os.environ.get("TUBEKIROKU_ALLOWED_HOSTS", "").split(",")
    local = LocalGuard(asgi, extra_hosts)
    public = PublicGuard(asgi, settings.connector_secret()) if public_port else None

    shown = "localhost" if host in ("0.0.0.0", "::") else host
    print(f"TubeKiroku dashboard: http://{shown}:{port}/   MCP endpoint: http://{shown}:{port}/mcp", file=sys.stderr)
    if public_port:
        print(f"Public MCP endpoint on port {public_port}: /mcp/<secret> (see the dashboard)", file=sys.stderr)
    if not _is_loopback(host) and not os.environ.get("TUBEKIROKU_IN_CONTAINER"):
        print(
            f"WARNING: the dashboard and /mcp on port {port} have no login. Binding to {host} exposes them to"
            " your network; prefer 127.0.0.1.",
            file=sys.stderr,
        )
    asyncio.run(serve(local, public, host, port, public_port))


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="tubekiroku", description="Self-hosted YouTube transcript MCP server")
    parser.add_argument(
        "--transport",
        choices=["stdio", "http"],
        default=os.environ.get("TUBEKIROKU_TRANSPORT", "stdio"),
        help="stdio for local clients (default), http for Streamable HTTP plus the local dashboard",
    )
    parser.add_argument("--host", default=os.environ.get("TUBEKIROKU_HOST", "127.0.0.1"))
    parser.add_argument("--port", type=int, default=int(os.environ.get("TUBEKIROKU_PORT", "8000")))
    parser.add_argument(
        "--public-port",
        type=int,
        default=int(os.environ["TUBEKIROKU_PUBLIC_PORT"]) if os.environ.get("TUBEKIROKU_PUBLIC_PORT") else None,
        help="Also serve the secret-protected MCP endpoint on this port, for a tunnel (ChatGPT, claude.ai)",
    )
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, stream=sys.stderr, format="%(levelname)s %(name)s: %(message)s")

    if args.transport == "stdio":
        create_server().run()
    else:
        run_http(args.host, args.port, args.public_port)
