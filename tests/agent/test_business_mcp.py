import asyncio
import json

import pytest

from nanobot.agent.tools.context import ToolContext
from nanobot.config.schema import ToolsConfig
from nanobot.providers.rag_chat import AgentSettings
from nanobot.rag_tools import ToolSession, business_tools


@pytest.fixture
def ctx(tmp_path):
    folder = tmp_path / "knowledge"
    folder.mkdir()
    (folder / "制度.md").write_text("设备由信息技术部发放。", encoding="utf-8")
    config = ToolsConfig(restrict_to_workspace=True)
    config.file.knowledge_search = True
    return ToolContext(config=config, workspace=str(tmp_path))


@pytest.mark.asyncio
async def test_session_reuses_refreshes_and_expires(ctx, monkeypatch):
    settings = AgentSettings(tool_transport="stdio", allowed_tools=["department_lookup"])
    pool = ToolSession(ctx, settings, idle_seconds=0.2)
    try:
        async with pool.acquire() as first:
            assert first.tool_names == ["department_lookup"]
        async with pool.acquire() as second:
            assert first is second
            assert pool.opens == pool.reuses == 1

        async def disconnected():
            raise ConnectionError()

        monkeypatch.setattr(first.get("department_lookup"), "ping", disconnected)
        async with pool.acquire() as third:
            assert third is not first and pool.opens == 2
            result = await third.execute("department_lookup", {"department": "财务部"})
            assert json.loads(result)["extension"] == "8203"
        await asyncio.wait_for(pool._timer, 5)
        assert pool._registry is None
    finally:
        await pool.aclose()
    with pytest.raises(RuntimeError, match="已关闭"):
        async with pool.acquire():
            pytest.fail("closed session")


@pytest.mark.asyncio
async def test_real_stdio_lifecycle(ctx, monkeypatch):
    settings = AgentSettings(tool_transport="stdio", tool_timeout=1)
    async with business_tools(ctx, settings) as registry:
        assert set(registry.tool_names) == {"knowledge_search", "department_lookup"}
        search = registry.get("knowledge_search")
        directory = registry.get("department_lookup")
        assert search.wrapped.name == "mcp_business_knowledge_search"
        assert search.wrapped._session is directory.wrapped._session
        result = await registry.execute("knowledge_search", {"query": "设备"})
        hit = json.loads(result)["hits"][0]
        assert hit == {"source": "knowledge/制度.md", "line": 1, "text": "设备由信息技术部发放。"}
        info = await registry.execute("department_lookup", {"department": "信息技术部"})
        assert json.loads(info)["extension"] == "8106"
        assert (await registry.execute("knowledge_search", {"query": "设备", "limit": 50})).is_error
        assert (await registry.execute("write_file", {})).is_error
        # Send invalid parameters directly to the server, bypassing client validation.
        session = search.wrapped._session
        bad = await session.call_tool("knowledge_search", {"query": "设备", "path": "../"})
        assert bad.isError
        assert (await session.call_tool("unknown", {})).isError

        async def slow(*args, **kwargs):
            await asyncio.sleep(10)

        with monkeypatch.context() as patch:
            patch.setattr(session, "call_tool", slow)
            timeout = await registry.execute("knowledge_search", {"query": "设备"})
            assert timeout.is_error and "timed out" in timeout
    closed = await asyncio.wait_for(registry.execute("knowledge_search", {"query": "设备"}), 3)
    assert closed.is_error


@pytest.mark.asyncio
async def test_mcp_respects_file_switch(ctx):
    ctx.config.file.enable = False
    async with business_tools(ctx, AgentSettings(tool_transport="stdio")) as registry:
        assert registry.tool_names == ["department_lookup"]
        session = registry.get("department_lookup").wrapped._session
        assert (await session.call_tool("knowledge_search", {"query": "设备"})).isError


@pytest.mark.asyncio
async def test_mcp_no_implicit_direct_fallback(ctx, monkeypatch):
    async def unavailable(*args, **kwargs):
        return {}

    monkeypatch.setattr("nanobot.agent.tools.mcp.connect_mcp_servers", unavailable)
    with pytest.raises(RuntimeError, match="MCP"):
        async with business_tools(ctx, AgentSettings(tool_transport="stdio")):
            pytest.fail("no direct fallback allowed")


@pytest.mark.asyncio
async def test_empty_allowlist(ctx):
    async with business_tools(ctx, AgentSettings(tool_transport="stdio", allowed_tools=[])) as registry:
        assert registry.tool_names == []
