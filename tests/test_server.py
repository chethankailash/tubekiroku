import json

from conftest import VIDEO
from mcp.client import Client

from tubekiroku import __version__
from tubekiroku.server import create_server

TOOLS = {
    "server_info",
    "get_video_info",
    "list_languages",
    "get_transcript",
    "get_transcript_segment",
    "get_channel_info",
    "list_channel_videos",
    "import_channel",
    "refresh_channel",
    "get_job_status",
    "list_jobs",
    "cancel_job",
    "retry_job",
    "list_saved_channels",
}


async def test_tools_are_listed_with_schemas(app):
    async with Client(create_server(app, start_worker=False)) as client:
        tools = {t.name: t for t in (await client.list_tools()).tools}
        assert TOOLS <= set(tools)
        assert tools["get_transcript"].output_schema is not None
        assert "cursor" in tools["get_transcript"].input_schema["properties"]


async def test_server_info(app):
    async with Client(create_server(app, start_worker=False)) as client:
        result = await client.call_tool("server_info", {})
        assert result.structured_content["version"] == __version__


async def test_get_transcript_and_continue(app):
    async with Client(create_server(app, start_worker=False)) as client:
        first = await client.call_tool("get_transcript", {"video": VIDEO, "max_segments": 30})
        page = first.structured_content
        assert not first.is_error and page["offset"] == 0 and page["next_cursor"]
        assert page["text"].startswith("[00:00] line 0")
        second = await client.call_tool("get_transcript", {"cursor": page["next_cursor"]})
        assert second.structured_content["end_of_transcript"] is True


async def test_errors_carry_stable_codes(app):
    async with Client(create_server(app, start_worker=False)) as client:
        result = await client.call_tool("get_transcript", {"video": "not a youtube link"})
        assert result.is_error
        text = result.content[0].text
        payload = json.loads(text[text.index("{") :])
        assert payload["code"] == "invalid_input" and payload["retryable"] is False


async def test_import_flow_through_mcp(app, channel_source, source):
    from conftest import CHANNEL_ID, make_cues

    ids = [f"MCP{i:08d}" for i in range(3)]
    channel_source.add(CHANNEL_ID, "Example Channel", "@example", ids)
    for v in ids:
        source.add(v, make_cues(2))
    async with Client(create_server(app, start_worker=False)) as client:
        preview = await client.call_tool("import_channel", {"channel": "@example"})
        assert preview.structured_content["status"] == "preview"
        started = await client.call_tool("import_channel", {"channel": "@example", "confirm": True})
        job_id = started.structured_content["job_id"]
        while app.jobs.step():
            pass
        status = await client.call_tool("get_job_status", {"job_id": job_id})
        assert status.structured_content["status"] == "completed"
        assert status.structured_content["totals"]["ready"] == 3
        saved = await client.call_tool("list_saved_channels", {})
        assert saved.structured_content["channels"][0]["saved_transcripts"] == 3
        missing = await client.call_tool("get_job_status", {"job_id": "job_99"})
        assert missing.is_error and '"not_found"' in missing.content[0].text


async def test_search_through_mcp(app):
    async with Client(create_server(app, start_worker=False)) as client:
        await client.call_tool("get_transcript", {"video": VIDEO})
        result = await client.call_tool("search_transcripts", {"query": '"line 17"'})
        hit = result.structured_content["hits"][0]
        assert hit["video_id"] == VIDEO and hit["timestamp"] == "01:08" and "**line 17**" in hit["excerpt"]


async def test_destructive_tools_are_annotated_and_preview_first(app):
    async with Client(create_server(app, start_worker=False)) as client:
        tools = {t.name: t for t in (await client.list_tools()).tools}
        assert tools["delete_video"].annotations.destructive_hint is True
        assert tools["search_transcripts"].annotations.read_only_hint is True
        await client.call_tool("get_transcript", {"video": VIDEO})
        preview = await client.call_tool("delete_video", {"video": VIDEO})
        assert preview.structured_content["status"] == "preview"
        listed = await client.call_tool("list_saved_videos", {})
        assert listed.structured_content["total"] == 1
