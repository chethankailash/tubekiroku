# Changelog

## 0.1.0

First release.

- **Single videos:** metadata, caption languages, paginated verbatim transcripts with continuation cursors,
  timed segments with context, and timestamp jump links. Transcript versions are immutable, so citations stay valid.
- **Channels:** preview, then import the latest N or all uploads as a durable background job that resumes after
  restarts, retries with backoff and pauses when YouTube blocks the network. Refresh fetches only new uploads.
- **Search:** SQLite FTS5 over overlapping caption windows, so phrases match across caption boundaries. Results
  report coverage, so "no hits" is never mistaken for "not mentioned".
- **Files:** import SRT, VTT and TXT from a dedicated inbox folder; export TXT, Markdown or a ZIP with a manifest.
- **Deletion** of videos and channels, with secure delete in SQLite.
- **Docker:** image on GHCR for amd64 and arm64, a local dashboard, and an optional Cloudflare tunnel with a
  secret-protected endpoint for ChatGPT and claude.ai.
