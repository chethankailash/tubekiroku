import re
from contextlib import asynccontextmanager

import httpx
import pytest
from conftest import VIDEO
from mcp.server.transport_security import TransportSecuritySettings

from tubekiroku.dashboard import Dashboard
from tubekiroku.server import create_server
from tubekiroku.web import LocalGuard, PublicGuard

INIT = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "0"}},
}
MCP_HEADERS = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}


@pytest.fixture(autouse=True)
def secret(monkeypatch):
    monkeypatch.setenv("TUBEKIROKU_SECRET", "s3cret-value")


@asynccontextmanager
async def running(app):
    """Run the app's lifespan inside the test's own task, as the MCP session manager requires."""
    mcp = create_server(app, start_worker=False)
    dashboard = Dashboard(app, public_port=8001)
    dashboard.register(mcp)
    asgi = mcp.streamable_http_app(transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False))
    async with asgi.router.lifespan_context(asgi):
        yield LocalGuard(asgi), PublicGuard(asgi, "s3cret-value"), dashboard


def client(asgi, base="http://localhost:8000"):
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=asgi), base_url=base)


async def test_local_guard_blocks_foreign_hosts(app):
    async with running(app) as (local, _, _):
        async with client(local) as c:
            assert (await c.get("/healthz")).status_code == 200
        async with client(local, "http://127.0.0.1:8000") as c:
            assert (await c.get("/")).status_code == 200
        async with client(local, "http://evil.example:8000") as c:  # DNS rebinding
            assert (await c.get("/")).status_code == 403
            assert (await c.post("/mcp", json=INIT, headers=MCP_HEADERS)).status_code == 403


async def test_public_guard_exposes_only_mcp_with_secret(app):
    async with running(app) as (_, public, _), client(public, "https://abc.trycloudflare.com") as c:
        for path in ("/", "/library", "/healthz", "/exports/download/x.zip", "/mcp", "/mcp/wrong-secret"):
            assert (await c.get(path)).status_code == 404, path
        assert (await c.post("/mcp", json=INIT, headers=MCP_HEADERS)).status_code == 404
        ok = await c.post("/mcp/s3cret-value", json=INIT, headers=MCP_HEADERS)
        assert ok.status_code == 200 and "tubekiroku" in ok.text
        bearer = await c.post("/mcp", json=INIT, headers={**MCP_HEADERS, "Authorization": "Bearer s3cret-value"})
        assert bearer.status_code == 200
        wrong = await c.post("/mcp", json=INIT, headers={**MCP_HEADERS, "Authorization": "Bearer nope"})
        assert wrong.status_code == 404


async def test_dashboard_pages_render(app):
    app.library.get_transcript(VIDEO)
    async with running(app) as (local, _, _), client(local) as c:
        home = await c.get("/")
        assert "claude mcp add --transport http tubekiroku http://localhost:8000/mcp" in home.text
        assert "s3cret-value" in home.text  # behind "Show secret", on the local page only
        lib = await c.get("/library")
        assert "Deploying a sample service" in lib.text and "1 videos with saved transcripts" in lib.text
        hits = await c.get("/library", params={"q": '"line 17"'})
        assert "<mark>line 17</mark>" in hits.text and "&amp;t=68s" in hits.text
        assert (await c.get("/channels")).status_code == 200
        assert (await c.get("/exports")).status_code == 200


async def test_dashboard_escapes_untrusted_titles(app, source):
    source.add("XSSVIDEO001", source.tracks[VIDEO][next(iter(source.tracks[VIDEO]))], title="<script>alert(1)</script>")
    app.library.get_transcript("XSSVIDEO001")
    async with running(app) as (local, _, _), client(local) as c:
        page = (await c.get("/library")).text
    assert "<script>alert(1)" not in page and "&lt;script&gt;alert(1)" in page


async def test_actions_require_csrf_token(app):
    app.library.get_transcript(VIDEO)
    async with running(app) as (local, _, dashboard), client(local) as c:
        forged = await c.post("/actions/delete-video", data={"video": VIDEO})
        assert forged.status_code == 403
        assert app.manager.list_videos().total == 1
        ok = await c.post(
            "/actions/delete-video",
            data={"video": VIDEO, "csrf": dashboard.csrf},
            headers={"referer": "http://localhost:8000/library"},
        )
        assert ok.status_code == 303 and ok.headers["location"].startswith("/library?msg=Deleted")
    assert app.manager.list_videos().total == 0


async def test_export_and_download(app):
    app.library.get_transcript(VIDEO)
    async with running(app) as (local, _, dashboard), client(local) as c:
        form = {"csrf": dashboard.csrf, "format": "markdown", "layout": "zip", "timestamps": "1"}
        r = await c.post("/actions/export", data=form)
        assert r.status_code == 303 and r.headers["location"].startswith("/exports?msg=Created")
        page = (await c.get("/exports")).text
        name = re.search(r'/exports/download/([^"]+\.zip)"', page).group(1)
        download = await c.get(f"/exports/download/{name}")
        assert download.status_code == 200 and download.content[:2] == b"PK"
        assert (await c.get("/exports/download/..%2Flibrary.sqlite3")).status_code == 404
        assert (await c.get("/exports/download/../library.sqlite3")).status_code == 404


async def test_errors_come_back_as_flash_messages(app):
    async with running(app) as (local, _, dashboard), client(local) as c:
        r = await c.post(
            "/actions/delete-video",
            data={"video": "NOTAVIDEO00", "csrf": dashboard.csrf},
            headers={"referer": "http://localhost:8000/library"},
        )
        assert r.status_code == 303 and "err=" in r.headers["location"]


def test_tunnel_url_from_env(app, monkeypatch):
    monkeypatch.setenv("TUBEKIROKU_PUBLIC_URL", "https://my.example.com/")
    assert Dashboard(app, 8001).tunnel_url() == "https://my.example.com"


def test_connector_secret_is_generated_once(settings, monkeypatch):
    monkeypatch.delenv("TUBEKIROKU_SECRET", raising=False)
    first = settings.connector_secret()
    assert len(first) >= 32 and settings.connector_secret() == first
    assert (settings.data_dir / "connector-secret").stat().st_mode & 0o777 == 0o600
