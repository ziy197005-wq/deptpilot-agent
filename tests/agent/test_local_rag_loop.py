import json

import httpx
import pytest

from nanobot.providers.rag_chat import AgentSettings, RagChat
from scripts.local_agent import ROOT, Config, LocalProvider, run


def call(name, **args):
    return {"tool_calls": [{"function": {"name": name, "arguments": args}}]}


def decision(source, department=""):
    return {"content": json.dumps(dict(source=source, department=department))}


async def simulate(tmp_path, question, *responses, transport="direct"):
    docs = tmp_path / "knowledge"
    docs.mkdir()
    (docs / "guide.txt").write_text("设备由运营部负责。", encoding="utf-8")
    config = Config.model_validate_json((ROOT / "configs/local-rag.json").read_bytes())
    config.agents.defaults.workspace = str(tmp_path)
    config.tools.file.knowledge_embedding = ""
    replies = list(responses)

    def mock(request):
        payload = json.loads(request.content)
        assert not payload["think"]
        assert payload["keep_alive"] == 0
        if payload.get("tools"):
            assert {t["function"]["name"] for t in payload["tools"]} == {
                "knowledge_search", "department_lookup",
            }
        return httpx.Response(200, json={"done": True, "message": {
            "role": "assistant", "content": "", **replies.pop(0),
        }})

    chat = RagChat(config, AgentSettings(tool_transport=transport), transport=httpx.MockTransport(mock))
    result = await run(question, config, LocalProvider(chat))
    assert not result.error
    assert not replies, result.final_content
    return result


@pytest.mark.asyncio
async def test_mcp_two_step_agent(tmp_path):
    result = await simulate(tmp_path, "设备部门的分机？", call("knowledge_search", query="设备"),
                            decision(1, "运营部"), decision(1, "运营部"), transport="stdio")
    assert result.tools_used == ["knowledge_search", "department_lookup"]
    assert "运营部" in result.final_content and "未查到" in result.final_content


@pytest.mark.asyncio
async def test_ollama_native_tool_messages(tmp_path):
    config = Config.model_validate_json((ROOT / "configs/local-rag.json").read_bytes())
    config.agents.defaults.workspace = str(tmp_path)
    requests = []

    def mock(req):
        assert req.url.path == "/api/chat"
        body = json.loads(req.content)
        assert body["keep_alive"] == 0 and body["think"] is False
        assert body["options"]["num_ctx"] == 4096
        requests.append(body)
        message = call("department_lookup", department="财务部") if len(requests) == 1 else {"content":"8203"}
        return httpx.Response(200, json={"done": True, "message": message})

    chat = RagChat(config, AgentSettings(strategy="native"), transport=httpx.MockTransport(mock))
    result = await run("财务部分机？", config, LocalProvider(chat))
    assert result.final_content == "8203"
    messages = requests[1]["messages"]
    assert messages[-2]["tool_calls"][0]["function"]["arguments"] == {"department":"财务部"}
    assert messages[-1]["tool_name"] == "department_lookup"


@pytest.mark.asyncio
async def test_native_openai_compatible_roundtrip(tmp_path, monkeypatch):
    monkeypatch.setenv("NANOBOT_RAG_API_KEY", "mock-key")
    config = Config.model_validate_json((ROOT / "configs/local-rag.json").read_bytes())
    config.agents.defaults.workspace = str(tmp_path)
    preset = config.model_presets["primary"]
    preset.provider = "custom"
    preset.model = "example-model"
    config.providers.custom.api_base = "https://example.invalid/v1"
    requests = []

    def mock(req):
        payload = json.loads(req.content)
        requests.append(payload)
        assert payload["model"] == "example-model"
        assert "keep_alive" not in payload and "think" not in payload
        message = {"role": "assistant", "content": "财务部 8203"}
        if len(requests) == 1:
            message = {"role": "assistant", "content": None, "tool_calls": [{
                "id": "lookup", "type": "function", "function": {
                    "name": "department_lookup", "arguments": json.dumps({"department": "财务部"}),
                },
            }]}
        return httpx.Response(200, json={"model": preset.model, "choices": [{
            "index": 0, "message": message, "finish_reason": "tool_calls" if len(requests) == 1 else "stop",
        }]})

    from nanobot.providers.openai_compat_provider import OpenAICompatProvider
    from openai import AsyncOpenAI

    def build(provider):
        provider._client = AsyncOpenAI(api_key="mock-key", base_url=config.providers.custom.api_base,
                                        http_client=httpx.AsyncClient(transport=httpx.MockTransport(mock)))

    monkeypatch.setattr(OpenAICompatProvider, "_build_client", build)
    chat = RagChat(config, AgentSettings(strategy="native"))
    result = await run("财务部分机？", config, LocalProvider(chat))
    assert not result.error, result.error
    assert result.final_content == "财务部 8203"
    assert len(requests) == 2
    assert requests[1]["messages"][-1]["tool_call_id"] == "lookup"
    assert "8203" in requests[1]["messages"][-1]["content"]


@pytest.mark.asyncio
async def test_direct(tmp_path):
    result = await simulate(tmp_path, "你好", {"content": "您好"})
    assert result.final_content == "您好" and not result.tools_used


@pytest.mark.asyncio
async def test_integer(tmp_path):
    assert (await simulate(tmp_path, "1+2是多少？")).final_content == "3"


@pytest.mark.asyncio
async def test_rewrite_and_cite(tmp_path):
    result = await simulate(tmp_path, "谁负责设备？", call("knowledge_search", query="器材"),
                            {"content": "设备"}, decision(1))
    assert result.tools_used == ["knowledge_search", "knowledge_search"]
    assert "knowledge/guide.txt:1" in result.final_content


@pytest.mark.asyncio
async def test_unsupported(tmp_path):
    result = await simulate(tmp_path, "设备价格", call("knowledge_search", query="设备"),
                            decision(0), {"content": "设备费用"}, decision(0))
    assert result.tools_used == ["knowledge_search", "knowledge_search"]
    assert result.final_content == "资料不足。"


@pytest.mark.asyncio
async def test_rejected_evidence_not_reused(tmp_path):
    result = await simulate(tmp_path, "设备费用", call("knowledge_search", query="设备"),
                            decision(0), {"content":"价格"})
    assert result.final_content == "资料不足。"
    assert len(result.tools_used) == 2


@pytest.mark.asyncio
async def test_invalid_source_and_repeated_query_fail_closed(tmp_path):
    result = await simulate(tmp_path, "设备费用", call("knowledge_search", query="设备"),
                            decision(True), {"content":"设备？"})
    assert result.final_content == "资料不足。"
    assert result.tools_used == ["knowledge_search"]


@pytest.mark.asyncio
async def test_guessed_department_must_be_verified(tmp_path):
    result = await simulate(tmp_path, "设备部门分机？", call("department_lookup", department="财务部"),
                            decision(1, "运营部"), decision(1, "运营部"))
    assert result.tools_used == ["knowledge_search", "department_lookup"]
    assert "运营部" in result.final_content and "8203" not in result.final_content
    assert "未查到" in result.final_content


@pytest.mark.asyncio
async def test_directory(tmp_path):
    result = await simulate(tmp_path, "财务部分机？", call("department_lookup", department="财务部"))
    assert result.tools_used == ["department_lookup"]
    assert "8203" in result.final_content
