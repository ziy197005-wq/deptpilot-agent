import json

import pytest

from nanobot.agent.tools import _local_memory as memory
from nanobot.agent.tools.context import ToolContext
from nanobot.agent.tools.knowledge import KnowledgeSearchTool, needs_rerank, offline_rank, weighted_fusion
from nanobot.config.schema import ToolsConfig


def test_host_guard_propagates_and_fails_closed(monkeypatch):
    import io
    from unittest.mock import MagicMock

    monkeypatch.setenv("NANOBOT_RAG_HOST_GUARD", "1")
    connection = MagicMock()
    monkeypatch.setattr(memory.socket, "create_connection", connection)
    for body, gib in [(b"3.2\n", 3.2), (b"nan\n", 0), (b"4", 0), (b"-1\n", 0), (b"\n", 0)]:
        connection.return_value.__enter__.return_value.makefile.return_value = io.BytesIO(body)
        assert memory.available_gib() == gib
    connection.side_effect = TimeoutError()
    assert not memory.room_for_model(embedding=True)
    assert not memory.room_for_model()


@pytest.mark.asyncio
async def test_wait_for_windows_release_and_unreachable_probe(monkeypatch):
    monkeypatch.setenv("NANOBOT_RAG_HOST_GUARD", "1")
    readings = iter([2.9, 3.1, 3.4, 3.6, 0.0])
    monkeypatch.setattr(memory, "available_gib", lambda: next(readings))
    assert await memory.ready_for_model(embedding=True)
    assert await memory.ready_for_model()
    assert not await memory.ready_for_model()


def test_index_acceptance_requires_real_storage_and_reuse():
    from scripts.accept_knowledge import verify_index
    from nanobot.agent.rag_runtime import RunTrace

    trace = RunTrace()
    data = dict(hits=[], mode="hybrid", storage="pgvector", indexed=0, reused=1, removed=0)
    trace.tool_done(trace.start("tool"), data)
    assert verify_index(trace.steps[0], (0, 1, 0))
    assert not verify_index(data, (1, 0, 0))
    assert not verify_index(dict(data, storage="memory_fallback"), (0, 1, 0))


def test_fusion_and_routing():
    laptop, card, exit_form = [{"source": "a", "line": n, "text": str(n)} for n in range(3)]
    semantic = [laptop, exit_form, card]
    assert weighted_fusion([card], semantic)[0] == laptop
    assert needs_rerank([card], semantic)
    assert needs_rerank([], semantic)
    assert not needs_rerank([laptop], semantic)
    assert not needs_rerank([laptop], [])


def test_offline_preserves_evidence():
    rows = [{"text": text} for text in [
        "新员工的门禁卡在入职当天由前台发放。", "离职时笔记本电脑应归还资产管理部。",
        "新员工领取笔记本电脑需向信息技术部提交设备申请单。"]]
    assert offline_rank(rows, "刚入职去哪领工作用的电脑？", 1) == [rows[2]]
    assert offline_rank(rows, "新员工门禁卡何时发放？", 1) == [rows[0]]


@pytest.mark.asyncio
async def test_low_ram_disables_model_calls(tmp_path, monkeypatch):
    monkeypatch.setattr(memory, "available_gib", lambda: 2.7)
    config = ToolsConfig()
    config.file.knowledge_embedding = "embed"
    config.file.knowledge_reranker = "chat"
    config.file.knowledge_memory_guard = True
    docs = tmp_path / "knowledge"
    docs.mkdir()
    (docs / "a.md").write_text("电脑申请\n门禁卡申请", encoding="utf-8")
    tool = KnowledgeSearchTool.create(ToolContext(config=config, workspace=str(tmp_path)))
    async def fail(*args, **kwargs):
        pytest.fail("Embedding model should not be loaded")
    monkeypatch.setattr(tool, "_embed", fail)
    data = json.loads(await tool.execute("电脑"))
    assert data["mode"] == "bm25_fallback" and data["reason"] == "low_memory"
    assert data["hits"][0]["line"] == 1
    monkeypatch.setattr(memory, "available_gib", lambda: 3.2)
    assert memory.room_for_model(embedding=True) and not memory.room_for_model()
