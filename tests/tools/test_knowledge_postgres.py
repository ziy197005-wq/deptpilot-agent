"""Explicit integration checks against the local Compose database only."""
import json
import os
from pathlib import Path

import pytest
from dotenv import dotenv_values

from nanobot.agent.tools.context import ToolContext
from nanobot.agent.tools.knowledge import KnowledgeSearchTool
from nanobot.config.schema import ToolsConfig


@pytest.mark.asyncio
async def test_database_unavailable(tmp_path, monkeypatch):
    from nanobot.agent.tools import _knowledge_db

    def offline(scope):
        raise RuntimeError("unavailable")

    async def embed(self, inputs):
        return [[1., 0.] for _ in inputs]

    monkeypatch.setenv("NANOBOT_RAG_PASSWORD", "unused")
    monkeypatch.setattr(_knowledge_db, "existing", offline)
    monkeypatch.setattr(KnowledgeSearchTool, "_embed", embed)
    docs = tmp_path / "knowledge"
    docs.mkdir()
    (docs / "guide.md").write_text("apple")
    config = ToolsConfig()
    config.file.knowledge_embedding = "test-model"
    tool = KnowledgeSearchTool.create(ToolContext(config=config, workspace=str(tmp_path)))
    result = json.loads(await tool.execute("fruit"))
    assert result["storage"] == "memory_fallback"
    assert result["mode"] == "hybrid" and result["hits"][0]["text"] == "apple"


@pytest.mark.asyncio
async def test_incomplete_scan_does_not_purge_persistent_vectors(tmp_path, monkeypatch):
    from nanobot.agent.tools import _knowledge_db as db

    stored = set()

    def sync(scope, keys, additions, query, min_similarity):
        stored.intersection_update(keys)
        stored.update(additions)
        return list(keys)

    async def embed(self, inputs):
        return [[1.] + [0.] * 1023 for _ in inputs]

    monkeypatch.setenv("NANOBOT_RAG_PASSWORD", "unused")
    monkeypatch.setattr(db, "existing", lambda scope: stored.copy())
    monkeypatch.setattr(db, "sync_rank", sync)
    monkeypatch.setattr(KnowledgeSearchTool, "_embed", embed)
    config = ToolsConfig()
    config.file.knowledge_embedding = "test-1024"
    tool = KnowledgeSearchTool.create(ToolContext(config=config, workspace=str(tmp_path)))
    docs = tmp_path / "knowledge"
    docs.mkdir()
    path = docs / "policy.md"
    path.write_bytes(b"badge")
    assert json.loads(await tool.execute("badge"))["indexed"] == 1
    path.write_bytes(b"\xff")
    incomplete = json.loads(await tool.execute("badge"))
    assert incomplete["skipped"] == 1 and not incomplete["hits"]
    assert stored == {db.digest("badge")}
    (docs / "other.md").write_bytes(b"travel")
    partial = json.loads(await tool.execute("travel"))
    assert partial["hits"][0]["text"] == "travel"
    assert partial["storage"] == "memory_fallback" and partial["sync_deferred"] == "incomplete_scan"
    assert stored == {db.digest("badge")}
    path.unlink()
    complete = json.loads(await tool.execute("travel"))
    assert complete["removed"] == 1 and stored == {db.digest("travel")}
    (docs / "other.md").unlink()
    assert json.loads(await tool.execute("travel"))["removed"] == 1
    assert not stored


@pytest.mark.asyncio
@pytest.mark.skipif(os.getenv("TEST_LOCAL_PGVECTOR") != "1", reason="requires local pgvector")
async def test_persistent_index(tmp_path, monkeypatch):
    env = dotenv_values(Path(__file__).resolve().parents[2] / ".env.rag", interpolate=False)
    monkeypatch.setenv("NANOBOT_RAG_PASSWORD", env["NANOBOT_RAG_PASSWORD"])
    config = ToolsConfig()
    config.file.knowledge_embedding = "test-1024"
    batches = []

    async def embed(self, inputs):
        batches.append(inputs)
        return [[float(t == "apple"), float(t != "apple")] + [0.] * 1022 for t in inputs]

    monkeypatch.setattr(KnowledgeSearchTool, "_embed", embed)

    async def search(root):
        tool = KnowledgeSearchTool.create(ToolContext(config=config, workspace=str(root)))
        result = json.loads(await tool.execute("fruit"))
        assert result["storage"] == "pgvector"
        return result

    first, second = tmp_path / "a", tmp_path / "b"
    for root in (first, second):
        (root / "knowledge").mkdir(parents=True)
        (root / "knowledge/items.md").write_text("apple\npear\npear", encoding="utf-8")
    assert (await search(first))["indexed"] == 2
    cached = await search(first)
    assert cached["reused"] == 2 and batches[-1] == ["fruit"]
    assert cached["hits"][0]["text"] == "pear"
    assert (await search(second))["indexed"] == 2
    path = first / "knowledge/items.md"
    path.write_text("apple\nplum", encoding="utf-8")
    from nanobot.agent.tools import _knowledge_db

    def interrupted(scope):
        raise RuntimeError("Simulated DB outage after document publication")

    with monkeypatch.context() as outage:
        outage.setattr(_knowledge_db, "existing", interrupted)
        tool = KnowledgeSearchTool.create(ToolContext(config=config, workspace=str(first)))
        fallback = json.loads(await tool.execute("fruit"))
        assert fallback["storage"]=="memory_fallback"
        assert fallback["hits"][0]["text"]=="plum"
    edited = await search(first)
    assert edited["indexed"] == edited["removed"] == edited["reused"] == 1
    assert batches[-1] == ["fruit", "plum"]
    assert edited["hits"][0]["text"] == "plum"
    for root in (first, second):
        (root / "knowledge/items.md").unlink()
        empty = await search(root)
        assert empty["removed"] == 2 and not empty["hits"]
