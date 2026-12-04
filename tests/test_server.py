from mcp.client import Client

from tubekiroku import __version__
from tubekiroku.server import create_server


async def test_server_lists_and_calls_server_info():
    async with Client(create_server()) as client:
        tools = await client.list_tools()
        assert "server_info" in {t.name for t in tools.tools}
        result = await client.call_tool("server_info", {})
        assert result.structured_content == {"name": "tubekiroku", "version": __version__, "status": "ok"}
