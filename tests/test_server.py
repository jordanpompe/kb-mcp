import pytest
from fastmcp.client import Client
from fastmcp.exceptions import ToolError

from kb_mcp.server import create_server


@pytest.fixture
def mcp(settings, store):
    return create_server(settings, store)


async def test_tools_are_listed_read_only_with_schemas(mcp):
    async with Client(mcp) as client:
        tools = {t.name: t for t in await client.list_tools()}
    assert set(tools) == {"search", "fetch", "recent", "status"}
    for tool in tools.values():
        assert tool.annotations.read_only_hint is True
        assert tool.annotations.destructive_hint is False
        assert tool.output_schema is not None
    assert tools["search"].input_schema["required"] == ["query"]
    assert tools["fetch"].input_schema["required"] == ["id"]


async def test_search_then_fetch_gives_a_citable_answer(mcp):
    async with Client(mcp) as client:
        found = await client.call_tool("search", {"query": "shipping labels down carrier API"})
        results = found.structured_content["results"]
        assert results[0]["id"] == "files:ops/2026-11-02-incident-shipping-labels.md"
        assert set(results[0]) >= {"id", "title", "url"}

        doc = await client.call_tool("fetch", {"id": results[0]["id"]})
        body = doc.structured_content
        assert set(body) >= {"id", "title", "text", "url", "metadata"}
        assert "63 orders went out" in body["text"]
        assert body["url"].startswith("https://")


async def test_bad_input_is_a_tool_error(mcp):
    async with Client(mcp) as client:
        with pytest.raises(ToolError, match="no document"):
            await client.call_tool("fetch", {"id": "files:missing.md"})
        with pytest.raises(ToolError, match="after"):
            await client.call_tool("search", {"query": "coffee", "after": "last tuesday"})


async def test_recent_and_status(mcp):
    async with Client(mcp) as client:
        recent = (await client.call_tool("recent", {"limit": 2})).structured_content["results"]
        status = (await client.call_tool("status", {})).structured_content
    assert recent[0]["id"] == "files:ops/team-handbook.md" or recent[0]["date"] >= recent[1]["date"]
    assert status["sources"]["files"]["items"] == 8
