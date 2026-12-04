"""HTTP serving: one ASGI app, two listeners.

- The local listener (dashboard + /mcp) is meant for this machine only. It has no login, so it checks the
  Host header (DNS-rebinding protection) and should be bound or published to loopback only.
- The public listener (optional, for a tunnel) exposes nothing but the MCP endpoint, and only with the
  connector secret: in the path (/mcp/<secret>, for clients without header support such as ChatGPT and
  claude.ai connectors) or as `Authorization: Bearer <secret>` on /mcp.
"""

from __future__ import annotations

import asyncio
import hmac
import logging
from collections.abc import Iterable

import uvicorn
from starlette.types import ASGIApp, Receive, Scope, Send

log = logging.getLogger(__name__)

LOOPBACK_HOSTS = {"localhost", "127.0.0.1", "[::1]", "::1"}


async def _reject(send: Send, status: int, body: bytes) -> None:
    await send(
        {"type": "http.response.start", "status": status, "headers": [(b"content-type", b"text/plain; charset=utf-8")]}
    )
    await send({"type": "http.response.body", "body": body})


def _header(scope: Scope, name: bytes) -> str:
    for key, value in scope.get("headers", []):
        if key == name:
            return value.decode("latin-1")
    return ""


def _hostname(host_header: str) -> str:
    host = host_header.strip().lower()
    if host.startswith("["):
        return host[: host.find("]") + 1]
    return host.rsplit(":", 1)[0] if ":" in host else host


class LocalGuard:
    """Only answer requests addressed to this machine by name: blocks DNS rebinding from web pages."""

    def __init__(self, app: ASGIApp, extra_hosts: Iterable[str] = ()) -> None:
        self.app = app
        self.allowed = LOOPBACK_HOSTS | {h.strip().lower() for h in extra_hosts if h.strip()}

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] in ("http", "websocket") and _hostname(_header(scope, b"host")) not in self.allowed:
            await _reject(send, 403, b"Forbidden host. The local dashboard only answers to localhost.")
            return
        await self.app(scope, receive, send)


class PublicGuard:
    """Expose only the MCP endpoint, and only with the connector secret."""

    def __init__(self, app: ASGIApp, secret: str, mcp_path: str = "/mcp") -> None:
        self.app = app
        self.secret = secret
        self.mcp_path = mcp_path
        self.secret_path = f"{mcp_path}/{secret}"

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            if scope["type"] == "lifespan":
                await self.app(scope, receive, send)
            return
        path = scope["path"].rstrip("/")
        if hmac.compare_digest(path.encode(), self.secret_path.encode()):
            scope = {**scope, "path": self.mcp_path, "raw_path": self.mcp_path.encode()}
        elif path == self.mcp_path and hmac.compare_digest(
            _header(scope, b"authorization").encode(), f"Bearer {self.secret}".encode()
        ):
            pass
        else:
            await _reject(send, 404, b"Not found")
            return
        await self.app(scope, receive, send)


async def serve(
    local_app: ASGIApp,
    public_app: ASGIApp | None,
    host: str,
    port: int,
    public_port: int | None,
) -> None:
    """Run the listeners together; the app's lifespan (MCP session manager) runs once, on the local one."""
    servers = [uvicorn.Server(uvicorn.Config(local_app, host=host, port=port, lifespan="on", log_level="info"))]
    if public_app is not None and public_port:
        servers.append(
            uvicorn.Server(uvicorn.Config(public_app, host=host, port=public_port, lifespan="off", log_level="info"))
        )
    tasks = [asyncio.create_task(s.serve()) for s in servers]
    done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    for s in servers:  # a signal reaches only one server; stop them all together
        s.should_exit = True
    await asyncio.gather(*pending, return_exceptions=True)
    for task in done:
        task.result()
