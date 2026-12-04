"""Local dashboard: connect clients, browse and search the library, follow imports, export and delete.

Server-rendered HTML, served only on the local listener (see web.py). State-changing forms carry a
per-process CSRF token, so other websites cannot submit them through the user's browser.
"""

from __future__ import annotations

import html
import json
import os
import secrets
import time
import urllib.request
from pathlib import Path
from urllib.parse import quote, urlencode, urlsplit

from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import FileResponse, HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse, Response

from tubekiroku import __version__, db
from tubekiroku.app import App
from tubekiroku.errors import TubeKirokuError


def esc(value: object) -> str:
    return html.escape("" if value is None else str(value), quote=True)


CSS = """
:root { --fg:#1f2328; --muted:#636c76; --line:#d8dee4; --bg:#f6f8fa; --card:#fff; --accent:#0b6e4f;
        --warn:#9a6700; --bad:#cf222e; --mono: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; }
@media (prefers-color-scheme: dark) { :root { --fg:#e6edf3; --muted:#9198a1; --line:#30363d; --bg:#0d1117;
        --card:#161b22; --accent:#3fb98a; --warn:#d29922; --bad:#f85149; } }
* { box-sizing: border-box; }
body { margin:0; font: 15px/1.5 system-ui, -apple-system, "Segoe UI", sans-serif; color:var(--fg); background:var(--bg); }
header { background:var(--card); border-bottom:1px solid var(--line); }
.wrap { max-width: 1040px; margin: 0 auto; padding: 0 20px; }
header .wrap { display:flex; gap:24px; align-items:center; height:56px; }
header b { font-size:17px; letter-spacing:.2px; } header b span { color:var(--accent); }
nav a { color:var(--muted); text-decoration:none; margin-right:16px; padding:17px 0; border-bottom:2px solid transparent; }
nav a.on { color:var(--fg); border-color:var(--accent); }
main { padding: 24px 0 64px; }
h1 { font-size:22px; margin:0 0 16px; } h2 { font-size:16px; margin:28px 0 10px; }
.card { background:var(--card); border:1px solid var(--line); border-radius:8px; padding:16px 18px; margin-bottom:14px; }
.stats { display:grid; grid-template-columns: repeat(auto-fit, minmax(150px,1fr)); gap:12px; }
.stat b { display:block; font-size:24px; } .stat span { color:var(--muted); font-size:13px; }
.muted { color:var(--muted); } .small { font-size:13px; }
code, pre { font-family:var(--mono); font-size:13px; }
pre { background:var(--bg); border:1px solid var(--line); border-radius:6px; padding:10px 12px; overflow:auto; margin:8px 0; white-space:pre-wrap; word-break:break-all; }
table { width:100%; border-collapse:collapse; } th, td { text-align:left; padding:8px 6px; border-bottom:1px solid var(--line); vertical-align:top; }
th { font-size:12px; text-transform:uppercase; letter-spacing:.4px; color:var(--muted); font-weight:600; }
a { color:var(--accent); }
button, .btn { font:inherit; font-size:13px; padding:5px 11px; border-radius:6px; border:1px solid var(--line); background:var(--card); color:var(--fg); cursor:pointer; }
button.primary { background:var(--accent); border-color:var(--accent); color:#fff; } button.danger { color:var(--bad); }
input, select { font:inherit; padding:6px 9px; border:1px solid var(--line); border-radius:6px; background:var(--card); color:var(--fg); }
form.inline { display:inline; } .row { display:flex; gap:8px; flex-wrap:wrap; align-items:center; }
.flash { border-left:3px solid var(--accent); } .flash.err { border-color:var(--bad); }
.pill { display:inline-block; font-size:12px; padding:1px 8px; border-radius:99px; border:1px solid var(--line); }
.pill.ok { color:var(--accent); } .pill.warn { color:var(--warn); } .pill.bad { color:var(--bad); }
mark { background: color-mix(in srgb, var(--accent) 22%, transparent); color:inherit; padding:0 2px; border-radius:3px; }
"""

JS = """
document.addEventListener('click', e => {
  const c = e.target.closest('[data-copy]');
  if (c) { navigator.clipboard.writeText(c.dataset.copy); const t = c.textContent; c.textContent = 'Copied';
           setTimeout(() => c.textContent = t, 1200); }
});
document.addEventListener('submit', e => {
  const m = e.target.dataset.confirm; if (m && !confirm(m)) e.preventDefault();
});
"""

STATUS_PILL = {
    "completed": "ok",
    "ready": "ok",
    "completed_with_issues": "warn",
    "fetching": "warn",
    "discovering": "warn",
    "queued": "warn",
    "failed": "bad",
    "cancelled": "bad",
}


class Dashboard:
    def __init__(self, app: App, public_port: int | None) -> None:
        self.app = app
        self.public_port = public_port
        self.csrf = secrets.token_urlsafe(24)
        self._tunnel: tuple[float, str | None] = (0.0, None)

    # ----- helpers -------------------------------------------------------------------------------

    def page(self, request: Request, title: str, active: str, body: str) -> HTMLResponse:
        msg, err = request.query_params.get("msg"), request.query_params.get("err")
        flash = ""
        if msg or err:
            flash = f'<div class="card flash{" err" if err else ""}">{esc(err or msg)}</div>'
        links = [
            ("/", "Connect", "home"),
            ("/library", "Library", "library"),
            ("/channels", "Channels & imports", "channels"),
            ("/exports", "Exports", "exports"),
        ]
        nav = "".join(f'<a href="{h}" class="{"on" if k == active else ""}">{t}</a>' for h, t, k in links)
        doc = f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>{esc(title)} · TubeKiroku</title>
<style>{CSS}</style></head><body><header><div class="wrap"><b>Tube<span>Kiroku</span></b><nav>{nav}</nav>
<span class="muted small" style="margin-left:auto">v{__version__}</span></div></header>
<main class="wrap">{flash}{body}</main><script>{JS}</script></body></html>"""
        return HTMLResponse(
            doc, headers={"X-Frame-Options": "DENY", "Content-Security-Policy": "frame-ancestors 'none'"}
        )

    def form(self, action: str, fields: dict[str, object], label: str, cls: str = "", confirm: str = "") -> str:
        hidden = "".join(f'<input type="hidden" name="{esc(k)}" value="{esc(v)}">' for k, v in fields.items())
        conf = f' data-confirm="{esc(confirm)}"' if confirm else ""
        return (
            f'<form class="inline" method="post" action="/actions/{action}"{conf}>'
            f'<input type="hidden" name="csrf" value="{self.csrf}">{hidden}<button class="{cls}">{esc(label)}</button></form>'
        )

    def tunnel_url(self) -> str | None:
        """A stable public URL from TUBEKIROKU_PUBLIC_URL, or the current quick-tunnel host from cloudflared."""
        if url := os.environ.get("TUBEKIROKU_PUBLIC_URL"):
            return url.rstrip("/")
        metrics = os.environ.get("TUBEKIROKU_TUNNEL_METRICS")
        if not metrics:
            return None
        checked, cached = self._tunnel
        if time.monotonic() - checked < 15:
            return cached
        try:
            with urllib.request.urlopen(f"{metrics.rstrip('/')}/quicktunnel", timeout=1.5) as resp:  # noqa: S310
                host = json.loads(resp.read()).get("hostname")
            cached = f"https://{host}" if host else None
        except (OSError, ValueError):
            cached = None
        self._tunnel = (time.monotonic(), cached)
        return cached

    def _counts(self) -> dict[str, int]:
        conn = db.open_db(self.app.settings.db_path)
        try:
            q = lambda sql: conn.execute(sql).fetchone()[0]  # noqa: E731
            return {
                "videos": q("SELECT count(DISTINCT video_id) FROM track_version WHERE is_current = 1"),
                "segments": q("SELECT coalesce(sum(cue_count), 0) FROM track_version WHERE is_current = 1"),
                "channels": q("SELECT count(DISTINCT channel_id) FROM job"),
                "active": q("SELECT count(*) FROM job WHERE status IN ('queued', 'discovering', 'fetching')"),
            }
        finally:
            conn.close()

    # ----- pages ---------------------------------------------------------------------------------

    async def home(self, request: Request) -> Response:
        counts = await run_in_threadpool(self._counts)
        tunnel = await run_in_threadpool(self.tunnel_url)
        secret = self.app.settings.connector_secret()
        local = f"{request.url.scheme}://{request.url.netloc}/mcp"
        docker_cfg = json.dumps(
            {
                "mcpServers": {
                    "tubekiroku": {
                        "command": "docker",
                        "args": [
                            "run",
                            "-i",
                            "--rm",
                            "-v",
                            "tubekiroku-data:/data",
                            "ghcr.io/chethankailash/tubekiroku",
                            "--transport",
                            "stdio",
                        ],
                    }
                }
            },
            indent=2,
        )
        stat = lambda n, label: f'<div class="card stat"><b>{n:,}</b><span>{label}</span></div>'  # noqa: E731

        def snippet(text: str) -> str:
            return f'<pre>{esc(text)}</pre><button data-copy="{esc(text)}">Copy</button>'

        if tunnel:
            public = f"{tunnel}/mcp/{secret}"
            remote = f"""<p>Public connector URL. It contains your secret: anyone with it can use this server,
so do not share it.</p>{snippet(public)}
<p class="small muted"><b>ChatGPT</b>: Settings → Apps &amp; Connectors → Advanced → Developer mode, then create a
connector with this URL and <i>No authentication</i>. <b>claude.ai</b>: Settings → Connectors → Add custom
connector, paste the URL.</p>"""
            if "trycloudflare.com" in tunnel:
                remote += '<p class="small muted">Quick-tunnel addresses change on every restart. For a fixed URL use a named tunnel or an ngrok static domain and set TUBEKIROKU_PUBLIC_URL.</p>'
        elif self.public_port:
            remote = f"""<p>The public endpoint is listening on port {self.public_port}, but no tunnel was detected.
Start one with <code>docker compose --profile tunnel up -d</code>, or point your own tunnel at port
{self.public_port} and set <code>TUBEKIROKU_PUBLIC_URL</code>. The path is <code>/mcp/&lt;secret&gt;</code>.</p>
<p class="small muted">Clients that support headers can call <code>/mcp</code> with <code>Authorization: Bearer &lt;secret&gt;</code>.</p>
<details><summary class="small">Show secret</summary>{snippet(secret)}</details>"""
        else:
            remote = """<p>ChatGPT and claude.ai connect from the internet, so they need a public URL. Run with
<code>docker compose --profile tunnel up -d</code> (see the README) to enable the protected public endpoint.</p>"""

        body = f"""<h1>Connect an assistant</h1>
<div class="stats">{stat(counts["videos"], "videos with transcripts")}{stat(counts["segments"], "segments indexed")}
{stat(counts["channels"], "channels imported")}{stat(counts["active"], "imports running")}</div>
<h2>Claude Code, Cursor, VS Code (this computer)</h2>
<div class="card"><p>Streamable HTTP endpoint on this machine:</p>{snippet(local)}
<p class="small muted">Claude Code:</p>{snippet(f"claude mcp add --transport http tubekiroku {local}")}</div>
<h2>Claude Desktop and other stdio clients</h2>
<div class="card"><p class="small muted">Add to the client's MCP config. Uses the same library volume as this server.</p>
{snippet(docker_cfg)}</div>
<h2>ChatGPT and claude.ai on the web</h2><div class="card">{remote}</div>
<p class="small muted">Library: <code>{esc(self.app.settings.data_dir)}</code> · import folder:
<code>{esc(self.app.settings.import_dir)}</code></p>"""
        return self.page(request, "Connect", "home", body)

    async def library(self, request: Request) -> Response:
        q = request.query_params.get("q", "").strip()
        channel = request.query_params.get("channel") or None
        cursor = request.query_params.get("cursor") or None
        search_form = f"""<form class="row card" method="get" action="/library">
<input name="q" value="{esc(q)}" placeholder="Search transcripts, e.g. docker swarm" style="flex:1;min-width:240px">
{f'<input type="hidden" name="channel" value="{esc(channel)}">' if channel else ""}
<button class="primary">Search</button>{'<a class="btn" href="/library">Clear</a>' if q else ""}</form>"""
        if q:
            try:
                result = await run_in_threadpool(self.app.search.search, q, channel, None, None, "auto", 3, 25, None)
            except TubeKirokuError as exc:
                return self.page(
                    request, "Library", "library", search_form + f'<div class="card flash err">{esc(exc.message)}</div>'
                )
            rows = "".join(self._hit_card(h) for h in result.hits)
            cov = result.coverage
            notes = [f"Searched {cov.searchable_videos} of {cov.videos_in_scope} videos."]
            if cov.without_transcript:
                notes.append(f"{cov.without_transcript} have no transcript.")
            if cov.active_jobs:
                notes.append("Imports are still running, so results may be incomplete.")
            if result.match == "any":
                notes.append("No passage had every word, so these match some of them.")
            body = f"""<h1>Search</h1>{search_form}<p class="muted small">{esc(" ".join(notes))}</p>
{rows or "<p>No matches.</p>"}"""
            return self.page(request, "Search", "library", body)

        listing = await run_in_threadpool(self.app.manager.list_videos, channel, cursor, 50)
        trs = "".join(
            f"""<tr><td><a href="{esc(v.url)}" target="_blank" rel="noopener">{esc(v.title or v.video_id)}</a>
<div class="muted small">{esc(v.channel_name)} · <code>{esc(v.video_id)}</code></div></td>
<td class="small">{esc(", ".join(v.tracks))}</td><td class="small">{v.segments:,}</td>
<td class="small muted">{esc((v.fetched_at or "")[:16].replace("T", " "))}</td>
<td>{
                self.form(
                    "delete-video",
                    {"video": v.video_id},
                    "Delete",
                    "danger",
                    f"Delete all saved transcripts of '{v.title or v.video_id}'? This cannot be undone.",
                )
            }</td></tr>"""
            for v in listing.videos
        )
        more = (
            f'<p><a class="btn" href="/library?{urlencode({"cursor": listing.next_cursor})}">Next page →</a></p>'
            if listing.next_cursor
            else ""
        )
        body = f"""<h1>Library</h1>{search_form}<p class="muted small">{listing.total:,} videos with saved transcripts.</p>
<div class="card"><table><thead><tr><th>Video</th><th>Tracks</th><th>Segments</th><th>Saved</th><th></th></tr></thead>
<tbody>{trs or '<tr><td colspan="5" class="muted">Nothing saved yet. Ask your assistant for a transcript, or import a channel.</td></tr>'}</tbody></table></div>{more}"""
        return self.page(request, "Library", "library", body)

    def _hit_card(self, h) -> str:
        parts = esc(h.excerpt).split("**")
        excerpt = "".join(f"<mark>{p}</mark>" if i % 2 else p for i, p in enumerate(parts))
        link = (
            f'<a href="{esc(h.url)}" target="_blank" rel="noopener">▶ {esc(h.timestamp)}</a>'
            if h.url
            else '<span class="muted">untimed</span>'
        )
        return f"""<div class="card"><div class="row"><b>{esc(h.title or h.video_id)}</b>
<span class="muted small">{esc(h.channel_name)}</span><span style="margin-left:auto">{link}</span></div>
<p class="small" style="margin-bottom:0">{excerpt}</p></div>"""

    async def channels(self, request: Request) -> Response:
        saved = await run_in_threadpool(self.app.channels.saved)
        jobs = await run_in_threadpool(self.app.jobs.list_jobs, 25)
        ch_rows = "".join(
            f"""<tr><td><a href="{esc(c.url)}" target="_blank" rel="noopener">{esc(c.title or c.channel_id)}</a>
<div class="muted small">{esc(c.handle)}</div></td><td class="small">{c.saved_transcripts} / {c.known_videos}</td>
<td class="small"><a href="/library?channel={quote(c.channel_id)}">Browse</a></td>
<td><div class="row">{self.form("refresh-channel", {"channel": c.channel_id}, "Refresh")}
{
                self.form(
                    "delete-channel",
                    {"channel": c.channel_id},
                    "Delete",
                    "danger",
                    f"Delete {c.title or c.channel_id}, its import history and its saved transcripts?",
                )
            }</div></td></tr>"""
            for c in saved.channels
        )
        job_rows = ""
        for j in jobs.jobs:
            t = j.totals
            actions = ""
            if j.status in ("queued", "discovering", "fetching"):
                actions = self.form("cancel-job", {"job": j.job_id}, "Cancel")
            elif j.status in ("failed", "cancelled") or t.failed:
                actions = self.form("retry-job", {"job": j.job_id}, "Retry")
            job_rows += f"""<tr><td><code>{esc(j.job_id)}</code><div class="muted small">{esc(j.kind)}</div></td>
<td>{esc(j.channel.title or j.channel.channel_id)}<div class="muted small">{esc(j.scope)} · up to {j.limit}</div></td>
<td><span class="pill {STATUS_PILL.get(j.status, "")}">{esc(j.status.replace("_", " "))}</span></td>
<td class="small">{t.ready} ready · {t.absent} absent · {t.unavailable} unavailable · {t.failed} failed
{f" · {t.pending + t.retry} to go" if t.pending + t.retry else ""}<div class="muted small">{esc(j.guidance)}</div></td>
<td>{actions}</td></tr>"""
        body = f"""<h1>Channels &amp; imports</h1>
<form class="card row" method="post" action="/actions/import-channel" data-confirm="Start this import?">
<input type="hidden" name="csrf" value="{self.csrf}">
<input name="channel" placeholder="@handle or channel URL" required style="flex:1;min-width:220px">
<select name="scope"><option value="latest">Latest</option><option value="all">All uploads</option></select>
<input name="limit" type="number" min="1" max="1000" value="25" style="width:90px">
<input name="language" placeholder="lang (optional)" style="width:130px"><button class="primary">Import</button></form>
<h2>Saved channels</h2><div class="card"><table><thead><tr><th>Channel</th><th>Saved</th><th></th><th></th></tr></thead>
<tbody>{ch_rows or '<tr><td colspan="4" class="muted">No channels imported yet.</td></tr>'}</tbody></table></div>
<h2>Recent imports</h2><div class="card"><table><thead><tr><th>Job</th><th>Channel</th><th>Status</th><th>Progress</th><th></th></tr></thead>
<tbody>{job_rows or '<tr><td colspan="5" class="muted">No imports yet.</td></tr>'}</tbody></table></div>
<p class="small muted">Imports run in the background while this server is running. Reload to see progress.</p>"""
        return self.page(request, "Channels", "channels", body)

    def _export_files(self) -> list[Path]:
        d = self.app.settings.export_dir
        if not d.exists():
            return []
        return sorted(
            (p for p in d.iterdir() if p.is_file() and not p.name.endswith(".part")),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )

    async def exports(self, request: Request) -> Response:
        files = await run_in_threadpool(self._export_files)
        saved = await run_in_threadpool(self.app.channels.saved)
        options = "".join(
            f'<option value="{esc(c.channel_id)}">{esc(c.title or c.channel_id)}</option>' for c in saved.channels
        )
        rows = "".join(
            f"""<tr><td><a href="/exports/download/{quote(p.name)}">{esc(p.name)}</a></td>
<td class="small">{p.stat().st_size / 1024:,.1f} KB</td>
<td class="small muted">{time.strftime("%Y-%m-%d %H:%M", time.localtime(p.stat().st_mtime))}</td>
<td>{self.form("delete-export", {"name": p.name}, "Delete", "danger", f"Delete {p.name}?")}</td></tr>"""
            for p in files
        )
        body = f"""<h1>Exports</h1>
<form class="card row" method="post" action="/actions/export"><input type="hidden" name="csrf" value="{self.csrf}">
<select name="channel"><option value="">Whole library</option>{options}</select>
<select name="format"><option value="markdown">Markdown</option><option value="text">Plain text</option></select>
<select name="layout"><option value="zip">ZIP, one file per video</option><option value="combined">One combined file</option></select>
<label class="small"><input type="checkbox" name="timestamps" value="1" checked> timestamps</label>
<button class="primary">Create export</button></form>
<div class="card"><table><thead><tr><th>File</th><th>Size</th><th>Created</th><th></th></tr></thead>
<tbody>{rows or '<tr><td colspan="4" class="muted">No exports yet.</td></tr>'}</tbody></table></div>
<p class="small muted">Folder: <code>{esc(self.app.settings.export_dir)}</code></p>"""
        return self.page(request, "Exports", "exports", body)

    async def download(self, request: Request) -> Response:
        name = request.path_params["name"]
        d = self.app.settings.export_dir.resolve()
        path = (d / name).resolve()
        if path.parent != d or not path.is_file() or name.endswith(".part"):
            return PlainTextResponse("Not found", status_code=404)
        return FileResponse(path, filename=path.name)

    async def health(self, request: Request) -> Response:
        return JSONResponse({"status": "ok", "version": __version__})

    # ----- actions -------------------------------------------------------------------------------

    async def action(self, request: Request) -> Response:
        form = await request.form()
        if not secrets.compare_digest(str(form.get("csrf", "")), self.csrf):
            return PlainTextResponse("Invalid or expired form. Reload the page and try again.", status_code=403)
        name = request.path_params["name"]
        back_path = urlsplit(request.headers.get("referer") or "/").path or "/"  # same-host path only
        f = {k: str(v) for k, v in form.items()}
        try:
            msg = await run_in_threadpool(self._run_action, name, f)
        except TubeKirokuError as exc:
            return RedirectResponse(f"{back_path}?{urlencode({'err': exc.message})}", status_code=303)
        if name == "export":
            back_path = "/exports"
        return RedirectResponse(f"{back_path}?{urlencode({'msg': msg})}", status_code=303)

    def _run_action(self, name: str, f: dict[str, str]) -> str:
        a = self.app
        if name == "delete-video":
            return a.manager.delete_video(f["video"], confirm=True).message
        if name == "delete-channel":
            return a.manager.delete_channel(f["channel"], confirm=True).message
        if name == "cancel-job":
            return f"{f['job']}: {a.jobs.cancel(f['job']).status}"
        if name == "retry-job":
            return a.jobs.retry(f["job"]).guidance
        if name == "refresh-channel":
            return a.jobs.refresh(f["channel"], confirm=True).message
        if name == "import-channel":
            limit = int(f.get("limit") or 25)
            res = a.jobs.start_import(
                f["channel"], f.get("scope", "latest"), limit, f.get("language") or None, confirm=True
            )  # type: ignore[arg-type]
            return res.message
        if name == "export":
            res = a.exporter.export(
                channel=f.get("channel") or None,
                fmt=f.get("format", "markdown"),  # type: ignore[arg-type]
                layout=f.get("layout", "zip"),  # type: ignore[arg-type]
                timestamps=f.get("timestamps") == "1",
            )
            return f"Created {Path(res.path).name} ({res.videos_exported} transcripts)."
        if name == "delete-export":
            d = a.settings.export_dir.resolve()
            path = (d / f["name"]).resolve()
            if path.parent != d or not path.is_file():
                raise TubeKirokuError("not_found", "No such export.")
            path.unlink()
            return f"Deleted {path.name}."
        raise TubeKirokuError("invalid_input", f"Unknown action {name!r}.")

    def register(self, mcp) -> None:
        mcp.custom_route("/", methods=["GET"])(self.home)
        mcp.custom_route("/library", methods=["GET"])(self.library)
        mcp.custom_route("/channels", methods=["GET"])(self.channels)
        mcp.custom_route("/exports", methods=["GET"])(self.exports)
        mcp.custom_route("/exports/download/{name}", methods=["GET"])(self.download)
        mcp.custom_route("/healthz", methods=["GET"])(self.health)
        mcp.custom_route("/actions/{name}", methods=["POST"])(self.action)
