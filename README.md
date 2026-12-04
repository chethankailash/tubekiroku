# TubeKiroku

**A self-hosted MCP server for YouTube transcripts.** Connect it to Claude, ChatGPT or any other
[Model Context Protocol](https://modelcontextprotocol.io) client, then ask for a video's transcript,
read it page by page, and cite the exact moment behind an answer.

> *Kiroku* (記録) is Japanese for "record".

```
You:       What command does this tutorial use to deploy? https://youtu.be/...
Assistant: (calls get_transcript) At 12:34 the presenter runs `docker stack deploy ...`
           ▶ https://www.youtube.com/watch?v=...&t=754s
```

## Why

Pasting a YouTube link into an assistant identifies the video, but the assistant still needs the
spoken words to answer questions about what was actually said. TubeKiroku fetches the captions,
keeps them in a local library, and returns them with timestamps so every claim can be checked.

- **Full text, not a summary.** Transcripts are returned verbatim, in pages, with an explicit
  continuation cursor. Summarizing is the assistant's job, and it can tell when it has not read everything.
- **Citations that hold.** Every segment has a jump link. Transcript versions are immutable, so a
  citation still points to the same words after the captions change.
- **Honest failures.** No captions, wrong language, blocked network: each is a distinct error code.
  An empty or failed fetch is never presented as a complete transcript.
- **Runs on your machine.** Transcripts are fetched from your own connection and stored in a local
  SQLite file. No account, no hosted service, no telemetry.

## Status

Early development. Working today: single-video transcripts. In progress:

- [x] Single videos: metadata, caption languages, paginated transcripts, timed passages
- [ ] Channel imports as resumable background jobs
- [ ] Full-text search across your library with timestamped results
- [ ] Export (TXT / Markdown / ZIP), file import (SRT / VTT / TXT), deletion
- [ ] Docker image with HTTP transport, local setup page, and a tunnel profile for ChatGPT
- [ ] PyPI release and MCP Registry listing

## Install

Requires [uv](https://docs.astral.sh/uv/). TubeKiroku is not on PyPI yet, so run it from GitHub.

**Claude Code**

```bash
claude mcp add tubekiroku -- uvx --from git+https://github.com/chethankailash/tubekiroku tubekiroku
```

**Claude Desktop, Cursor, VS Code and other stdio clients**: add to the client's MCP config
(for Claude Desktop, `claude_desktop_config.json`):

```json
{
  "mcpServers": {
    "tubekiroku": {
      "command": "uvx",
      "args": ["--from", "git+https://github.com/chethankailash/tubekiroku", "tubekiroku"]
    }
  }
}
```

**Streamable HTTP** (for clients that connect by URL):

```bash
uvx --from git+https://github.com/chethankailash/tubekiroku tubekiroku --transport http --port 8000
# MCP endpoint: http://127.0.0.1:8000/mcp
```

ChatGPT and claude.ai on the web reach MCP servers from their own cloud, so they cannot see
`localhost`. A Docker setup with a protected tunnel is planned for them.

## Tools

| Tool | What it does |
| --- | --- |
| `get_video_info` | Resolve any YouTube link to its ID, title, channel and saved transcript versions. |
| `list_languages` | List caption tracks: language, origin (creator or automatic), saved or not. |
| `get_transcript` | The full transcript, one page at a time, as timestamped paragraphs or timed segments with jump links. |
| `get_transcript_segment` | The passage around a moment, with surrounding context, to verify a quote before citing it. |
| `server_info` | Version, health and library location. |

Errors are returned as JSON with a stable `code` (`invalid_input`, `no_captions`,
`language_unavailable`, `video_unavailable`, `empty_track`, `blocked`, `network_error`,
`upstream_error`, `cursor_invalid`) and a `retryable` flag.

## Configuration

| Variable | Default | Purpose |
| --- | --- | --- |
| `TUBEKIROKU_DATA_DIR` | `~/.local/share/tubekiroku` | Where the SQLite library lives. |
| `TUBEKIROKU_PROXY_URL` | unset | HTTP(S) proxy for YouTube requests, if your network is blocked. |
| `TUBEKIROKU_TRANSPORT` | `stdio` | `stdio` or `http`. |
| `TUBEKIROKU_HOST` / `TUBEKIROKU_PORT` | `127.0.0.1` / `8000` | HTTP bind address. |

## How it works

```
MCP client ──tools──▶ server.py ──▶ library.py ──▶ SQLite (videos, transcript versions, cues)
                                        │
                                        └──▶ sources/youtube.py ──▶ YouTube captions + oEmbed
```

`library.py` holds the logic (caching, versioning, paging) and knows nothing about MCP, so other
interfaces can reuse it. Sources sit behind a small adapter interface; file imports and the official
YouTube Data API are planned as additional adapters.

## Personal use and YouTube's terms

TubeKiroku is a tool you run yourself, for your own use. It retrieves captions that YouTube shows
publicly, from your own network, and stores them only on your machine. You are responsible for how you
use it and for complying with [YouTube's Terms of Service](https://www.youtube.com/t/terms) and the
rights of video creators. The project does not operate a public instance and does not redistribute
transcripts. Do not deploy it as a public service that fetches transcripts on behalf of others.

TubeKiroku is not affiliated with or endorsed by YouTube or Google.

## Development

```bash
git clone https://github.com/chethankailash/tubekiroku && cd tubekiroku
uv sync
uv run pytest            # tests use a fake source and never touch the network
uv run ruff check . && uv run ruff format --check .
npx @modelcontextprotocol/inspector uv run tubekiroku   # try the tools interactively
```

## License

[MIT](LICENSE)
