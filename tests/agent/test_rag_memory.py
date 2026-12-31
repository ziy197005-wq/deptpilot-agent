import json

import httpx
import pytest

from nanobot.agent import rag_memory
from nanobot.agent.rag_memory import LocalMemory, pack_history
from nanobot.providers.rag_chat import AgentSettings, RagChat
from nanobot.utils.helpers import estimate_message_tokens
from scripts.local_agent import Config, LocalProvider, ROOT, run


def test_scopes_and_deletion(tmp_path):
    root = tmp_path / "work"
    a = LocalMemory(root, "alice", "s1")
    a.record("first", "answer")
    a.update("team", "A")
    b = LocalMemory(root, "alice", "s2")
    assert not b.history() and b.notes() == {"team": "A"}
    b.update("team", "B")
    assert a.notes() == {"team": "B"}
    for other in [LocalMemory(root, "bob", "s1"), LocalMemory(tmp_path / "other", "alice", "s1")]:
        assert not other.history() and not other.notes()
    assert len(LocalMemory(root, "alice", "s1").history()) == 2
    assert a.clear_session() and not a.history()
    assert a.notes() == {"team": "B"}
    assert b.update("team", None) and not a.notes()


@pytest.mark.asyncio
async def test_recall_semantic_and_low_memory(tmp_path, monkeypatch):
    memory = LocalMemory(tmp_path / "w", "a", None)
    memory.update("语言", "中文")
    memory.update("部门", "运维")
    async def embed(inputs):
        return [[1, 0] if "部门" not in t else [0, 1] for t in inputs]
    monkeypatch.setattr(rag_memory, "room_for_model", lambda: True)
    notes, mode = await memory.recall("母语", AgentSettings(), embed)
    assert notes == ["语言：中文"] and mode.startswith("semantic")
    monkeypatch.setattr(rag_memory, "room_for_model", lambda: False)
    assert await memory.recall("部门", AgentSettings(), embed) == (["部门：运维"], "keywords")


def test_compression_retains_recent_and_relevant():
    history = []
    for i in range(20):
        history.extend([{"role": "user", "content": "差旅报销" if i == 0 else f"第{i}次会议"},
                        {"role": "assistant", "content": "会议记录需要在系统中存档。" * 4}])
    budget = sum(estimate_message_tokens(m) for m in history[:2] + history[-2:])
    selected, stats = pack_history(history, [], "报销期限", budget)
    assert selected == history[:2] + history[-2:]
    assert stats["used"] <= budget < stats["before"]
    assert not pack_history(history, ["偏好"], "申请", 0)[0]
    selected, stats = pack_history(history, [], "报销期限", AgentSettings().history_tokens)
    assert selected[:2] == history[:2] and selected[-2:] == history[-2:]
    assert stats["after"] == stats["used"] <= stats["budget"]
    print("estimated history tokens", stats)


@pytest.mark.asyncio
async def test_memory_not_sent_to_remote(tmp_path):
    import types

    config = Config.model_validate_json((ROOT / "configs/local-rag.json").read_bytes())
    config.agents.defaults.workspace = str(tmp_path / "workspace")
    memory = LocalMemory(tmp_path / "workspace", "a", "s")
    provider = types.SimpleNamespace(settings=AgentSettings(), backend=types.SimpleNamespace(local=False))
    with pytest.raises(ValueError, match="本地模型"):
        await run("你好", config, provider, memory)


@pytest.mark.asyncio
async def test_follow_up_uses_latest_question(tmp_path):
    config = Config.model_validate_json((ROOT / "configs/local-rag.json").read_bytes())
    root = tmp_path / "work"
    config.agents.defaults.workspace = str(root)
    config.tools.file.knowledge_embedding = ""
    config.tools.file.knowledge_reranker = ""
    memory = LocalMemory(root, "a", "s")
    memory.record("如何申请年假？", "请先填写申请表。")
    memory.update("年假", "下个月休假")
    (root / "knowledge").mkdir()
    (root / "knowledge/p.md").write_text("年假需要提前三天申请。", encoding="utf-8")
    payloads = []

    def mock(request):
        payloads.append(json.loads(request.content))
        msg = {"role": "assistant", "content": ""}
        if len(payloads) == 1:
            msg["tool_calls"] = [{"function": {"name": "knowledge_search", "arguments": {"query": "年假"}}}]
        else:
            msg["content"] = json.dumps({"source": 1, "department": "", "retry": ""})
        return httpx.Response(200, json={"done": True, "message": msg})

    chat = RagChat(config, AgentSettings(), transport=httpx.MockTransport(mock))
    result = await run("年假要提前几天？", config, LocalProvider(chat), memory)
    assert not result.error and "三天" in result.final_content
    initial = str(payloads[0]["messages"])
    assert "填写申请表" in initial and "下个月" in initial
    assert "年假要提前几天" in payloads[-1]["messages"][-1]["content"]
    assert [m["role"] for m in memory.history()] == ["user", "assistant"] * 2
