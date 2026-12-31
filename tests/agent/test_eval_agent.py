import json

import pytest

from nanobot.providers.base import LLMResponse
from scripts import eval_agent as bench


CASES = {c["id"]: c for c in json.loads((bench.DATA / "cases.json").read_text(encoding="utf-8"))}


def search(line):
    return {"stage": "tool", "name": "knowledge_search", "lines": [line], "mode": "bm25"}


def test_score_requires_correct_route_evidence_and_answer():
    badge = CASES["badge"]
    wrong = bench.score(badge, [search(1)], "工牌", "completed", 10)
    assert wrong["answer_ok"] and not wrong["hit3"] and not wrong["passed"]
    assert not bench.score(badge, [search(5)], "身份证", "completed", 5)["passed"]
    assert bench.score(badge, [search(1), search(5)], "工牌", "completed", 5)["passed"]
    assert not bench.score(CASES["laptop"], [search(3)], "信息技术部 8106", "completed", 2)["tools_ok"]
    assert not bench.score(CASES["unknown"], [search(3)], "资料不足，补贴500元", "completed", 5)["passed"]


def test_citation_and_refusal_are_separate():
    def grade(answer):
        return bench.score(CASES["badge"], [search(5)], answer, "completed", 2)
    assert grade("工牌 [knowledge/policy.md:5]")["citation_ok"]
    assert not grade("工牌 [knowledge/policy.md:4]")["citation_ok"]
    assert not grade("工牌")["citation_ok"]
    refusal = bench.score(CASES["unknown"], [search(1)], "资料不足。", "completed", 2)
    assert refusal["refusal_ok"] and refusal["citation_ok"] is None


def test_summary_excludes_failures_from_timings_only():
    failed = bench.score(CASES["math"], [], "", "TimeoutError", 999)
    ok = bench.score(CASES["math"], [], "42", "completed", 4)
    summary = bench.summarize([failed, ok])
    assert summary["tools_ok"]["rate"] == summary["passed"]["rate"] == 0.5
    assert summary["hit3"]["rate"] is None
    assert summary["median_ms"] == summary["p95_ms"] == 4


@pytest.mark.asyncio
async def test_unload_wait_is_bounded_and_returns_original_reply(monkeypatch):
    from unittest.mock import AsyncMock

    provider = bench.EvaluationProvider(bench.Replay(bench.AgentSettings()), guard=True)
    sleep = AsyncMock()
    monkeypatch.setattr(bench.asyncio, "sleep", sleep)
    monkeypatch.setattr(bench.LocalProvider, "chat", AsyncMock(return_value="answer"))
    checks = iter([False, True])
    monkeypatch.setattr(bench, "room_for_model", lambda: next(checks))
    assert await provider.chat([]) == "answer"
    sleep.assert_awaited_once_with(0.5)
    sleep.reset_mock()
    monkeypatch.setattr(bench, "room_for_model", lambda: False)
    await provider.chat([])
    assert sleep.await_count == 16


@pytest.mark.asyncio
async def test_model_comparison_and_guard(monkeypatch):
    config = bench.Config.model_validate_json((bench.ROOT / "configs/local-rag.json").read_bytes())
    config.agents.defaults.workspace = str(bench.DATA)
    config.tools.file.knowledge_embedding = config.tools.file.knowledge_reranker = ""
    settings = bench.AgentSettings(integer_shortcut=False)

    async def invoke(self, *args, **kwargs):
        return LLMResponse(content="42" if self.preset.model == "first" else "43", tool_calls=[])

    monkeypatch.setattr(bench.RagChat, "invoke", invoke)
    monkeypatch.setattr(bench, "room_for_model", lambda: True)
    monkeypatch.setattr("nanobot.agent.tools._local_memory.available_gib", lambda: 5.0)
    results = [await bench.evaluate(config, settings, [CASES["math"]], m) for m in ("first", "second")]
    assert [r["summary"]["passed"]["correct"] for r in results] == [1, 0]
    monkeypatch.setattr(bench, "room_for_model", lambda: False)
    with pytest.raises(SystemExit, match="内存不足"):
        await bench.evaluate(config, settings, [CASES["math"]], "third")
