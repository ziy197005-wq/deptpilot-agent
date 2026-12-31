import json

import httpx
import pytest

from nanobot.agent.tools.context import ToolContext
from nanobot.agent.tools.knowledge import KnowledgeSearchTool
from nanobot.agent.tools.loader import ToolLoader
from nanobot.agent.tools.registry import ToolRegistry
from nanobot.config.schema import ToolsConfig


def test_lexical_cache_keeps_both_passes_and_reads_current_sources():
    from nanobot.agent.tools.knowledge import _frequencies, _rank, offline_rank

    _frequencies.cache_clear()
    chunks = [dict(text=f"报账 {i}", line=i, source="first.md") for i in range(800)]
    for source in ("first.md", "second.md"):
        for chunk in chunks:
            chunk["source"] = source
        assert _rank(chunks, ["报账"], 1)[0]["source"] == source
        assert offline_rank(chunks, "报销", 1)[0]["source"] == source
    assert _frequencies.cache_info().hits == 2
    chunks[0]["text"] = "更新"
    assert _rank(chunks, ["更新"], 1) == chunks[:1]
    info = _frequencies.cache_info()
    large = [dict(text="expense " * 40)] * 800
    assert _rank(large, ["expense"], 1) == large[:1]
    assert _frequencies.cache_info() == info
    _frequencies.cache_clear()


@pytest.mark.asyncio
async def test_semantic_cache_and_fallback(tmp_path, registry, monkeypatch):
    docs = tmp_path / "knowledge"
    docs.mkdir()
    path = docs / "guide.md"
    path.write_text("expense\nlaptop", encoding="utf-8")
    tool = registry.get("knowledge_search")
    tool._model = "bge-m3:latest"
    calls = []

    async def embed(self, url, *, json):
        assert url == "http://127.0.0.1:11434/api/embed"
        calls.append(json["input"])
        vectors = [[0, 1] if text == "expense" else [1, 0] for text in json["input"]]
        return httpx.Response(200, request=httpx.Request("POST", url), json={"embeddings": vectors})

    monkeypatch.setattr(httpx.AsyncClient, "post", embed)
    for _ in range(2):
        data = json.loads(await tool.execute("computer"))
        assert data["mode"] == "hybrid"
        assert data["hits"][0]["text"] == "laptop"
    assert calls == [["computer", "expense", "laptop"], ["computer"]]
    path.write_text("expense\nnotebook", encoding="utf-8")
    assert json.loads(await tool.execute("computer"))["hits"][0]["text"] == "notebook"
    assert calls[-1] == ["computer", "notebook"]

    async def offline(*args, **kwargs):
        raise httpx.ConnectError("offline")

    monkeypatch.setattr(httpx.AsyncClient, "post", offline)
    path.write_text("expense", encoding="utf-8")
    data = json.loads(await tool.execute("expense"))
    assert data["mode"] == "bm25_fallback"
    assert data["reason"] == "embedding_error"
    assert list(tool._vectors) == ["expense"]
    assert [hit["text"] for hit in data["hits"]] == ["expense"]

    path.unlink()
    assert not json.loads(await tool.execute("expense"))["hits"]
    assert not tool._vectors


@pytest.mark.asyncio
async def test_normalization_and_similarity_filter(tmp_path, registry, monkeypatch):
    docs = tmp_path / "knowledge"
    docs.mkdir()
    (docs / "policy.md").write_text("年假审批\n差旅报销", encoding="utf-8")
    tool = registry.get("knowledge_search")
    tool._chunk_config.knowledge_query_expansion = True
    tool._chunk_config.knowledge_min_similarity = 0.45
    data = json.loads(await tool.execute("带薪休假"))
    assert data["normalized_hits"] == 1 and data["hits"][0]["text"] == "年假审批"
    tool._model = "mock"
    monkeypatch.delenv("NANOBOT_RAG_PASSWORD", raising=False)

    async def embed(inputs):
        return [[1., 0.] if s in ("假期", "年假审批") else [0., 1.] if s == "差旅报销" else [-1., 0.]
                for s in inputs]

    monkeypatch.setattr(tool, "_embed", embed)
    data = json.loads(await tool.execute("假期"))
    assert data["semantic_hits"] == 1 and [h["line"] for h in data["hits"]] == [1]
    assert not json.loads(await tool.execute("宠物"))["hits"]
    assert json.loads(await tool.execute("差旅"))["hits"][0]["line"] == 2


def test_fusion_rewards_consensus():
    from nanobot.agent.tools.knowledge import _fuse

    a, b, c = [{"source": "x", "line": n, "text": str(n)} for n in range(3)]
    assert _fuse([a, b], [c, b]) == [b, a, c]


def test_sentence_packing_and_overlap():
    from nanobot.agent.tools.knowledge import _sentence_windows, _passages
    from nanobot.agent.tools.filesystem_config import FileToolsConfig

    line = "甲" * 40 + "。" + "补办要登记。" + "乙" * 25 + "！"
    config = FileToolsConfig(knowledge_chunk_strategy="sentence", knowledge_chunk_size=64,
                             knowledge_chunk_overlap=10, knowledge_headings=True)
    chunks = list(_passages("policy.md", "# 门禁\n" + line, config))
    assert [x["text"] for x in chunks] == [line[:47], line[41:]]
    assert all(x["section"] == "门禁" and x["line"] == 2 for x in chunks)
    assert list(_sentence_windows("a" * 65, 64, 8)) == ["a" * 64, "a" * 9]
    for sample in ("甲" * 40 + "，" + "乙" * 40, "Hello. " * 40, "a!?" * 80, line):
        parts = list(_sentence_windows(sample, 64, 0))
        assert "".join(parts) == sample and max(map(len, parts)) <= 64


def test_citation_is_from_retrieved_passages():
    from scripts.local_rag import render_answer

    hits = [{"source": "knowledge/x.md", "line": 3}]
    for index in (0, -1, 2):
        assert render_answer({"source": index, "answer": "猜测"}, hits) == "资料不足。"
    assert render_answer({"source": 1, "answer": "七天"}, hits) == "七天 [knowledge/x.md:3]"


def test_opt_in(tmp_path):
    ctx = ToolContext(config=ToolsConfig(), workspace=str(tmp_path))
    assert KnowledgeSearchTool in ToolLoader().discover()
    assert not KnowledgeSearchTool.enabled(ctx)
    ctx.config.file.knowledge_search = True
    assert KnowledgeSearchTool.enabled(ctx)
    ctx.config.file.enable = False
    assert not KnowledgeSearchTool.enabled(ctx)


@pytest.fixture
def registry(tmp_path):
    config = ToolsConfig.model_validate({"file": {"knowledgeSearch": True}, "restrictToWorkspace": True})
    ctx = ToolContext(config=config, workspace=str(tmp_path))
    tools = ToolRegistry()
    ToolLoader(test_classes=[KnowledgeSearchTool]).load(ctx, tools)
    assert tools.has("knowledge_search")
    return tools


@pytest.mark.asyncio
async def test_rank_and_cite(tmp_path, registry):
    docs = tmp_path / "knowledge"
    docs.mkdir()
    (docs / "policy.md").write_text("# 费用\n差旅报销期限为七天。", encoding="utf-8-sig")
    (docs / "other.txt").write_text("报销流程\nVacation policy", encoding="utf-8")
    result = await registry.execute("knowledge_search", {"query": "差旅报销期限", "limit": 1})
    assert json.loads(result)["hits"] == [
        {"source": "knowledge/policy.md", "line": 2, "text": "差旅报销期限为七天。"}
    ]
    result = await registry.execute("knowledge_search", {"query": "vacation"})
    assert json.loads(result)["hits"][0]["line"] == 2


@pytest.mark.asyncio
async def test_no_hits_and_skipped(tmp_path, registry):
    docs = tmp_path / "knowledge"
    docs.mkdir()
    (tmp_path / "private.md").write_text("secret")
    (docs / ".hidden.txt").write_text("secret")
    (docs / "other.csv").write_text("secret")
    (docs / "broken.txt").write_bytes(b"\xff")
    (docs / "large.md").write_bytes(b"secret" * 50000)
    result = await registry.execute("knowledge_search", {"query": "secret"})
    assert json.loads(result) == {"hits": [], "skipped": 2}


@pytest.mark.asyncio
async def test_invalid_calls(tmp_path, registry):
    for params in ({"query": "  "}, {"query": "docs", "limit": 6}, {"query": "missing"}):
        assert (await registry.execute("knowledge_search", params)).is_error
