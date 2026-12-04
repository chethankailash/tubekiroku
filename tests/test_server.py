import json

from conftest import VIDEO
from mcp.client import Client

from tubekiroku import __version__
from tubekiroku.server import create_server

TOOLS = {"server_info", "get_video_info", "list_languages", "get_transcript", "get_transcript_segment"}


async def test_tools_are_listed_with_schemas(library, settings):
    async with Client(create_server(library, settings)) as client:
        tools = {t.name: t for t in (await client.list_tools()).tools}
        assert TOOLS <= set(tools)
        assert tools["get_transcript"].output_schema is not None
        assert "cursor" in tools["get_transcript"].input_schema["properties"]


async def test_server_info(library, settings):
    async with Client(create_server(library, settings)) as client:
        result = await client.call_tool("server_info", {})
        assert result.structured_content["version"] == __version__


async def test_get_transcript_and_continue(library, settings):
    async with Client(create_server(library, settings)) as client:
        first = await client.call_tool("get_transcript", {"video": VIDEO, "max_segments": 30})
        page = first.structured_content
        assert not first.is_error and page["offset"] == 0 and page["next_cursor"]
        assert page["text"].startswith("[00:00] line 0")
        second = await client.call_tool("get_transcript", {"cursor": page["next_cursor"]})
        assert second.structured_content["end_of_transcript"] is True


async def test_errors_carry_stable_codes(library, settings):
    async with Client(create_server(library, settings)) as client:
        result = await client.call_tool("get_transcript", {"video": "not a youtube link"})
        assert result.is_error
        text = result.content[0].text
        payload = json.loads(text[text.index("{") :])
        assert payload["code"] == "invalid_input" and payload["retryable"] is False
