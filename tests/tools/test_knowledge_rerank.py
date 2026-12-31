import json

import httpx
import pytest

from nanobot.agent.tools.knowledge import rerank
from scripts.eval_retrieval import metrics


def test_metrics_count_misses():
    scores = metrics([1, 2, 4, 0])
    assert scores == {"hit1": 0.25, "recall3": 0.5, "mrr": 0.4375}


@pytest.mark.asyncio
@pytest.mark.parametrize("best", [2, 0, 6, -1, True, "2", None])
async def test_promote_and_validate(monkeypatch, best):
    async def post(self, url, *, json):
        assert json["format"]["properties"]["best"]["enum"] == [1, 2, 3, 4, 5]
        return httpx.Response(200, request=httpx.Request("POST", url), json={
            "message": {"content": encode({"best": best})},
        })

    encode = json.dumps
    monkeypatch.setattr(httpx.AsyncClient, "post", post)
    hits = [{"text": str(i), "line": i} for i in range(6)]
    ranked, status = await rerank("query", hits, "model")
    if best == 2:
        assert status == "ok" and ranked == [hits[1], hits[0], *hits[2:]]
    else:
        assert status == "fallback" and ranked == hits


@pytest.mark.asyncio
async def test_offline_and_single_hit(monkeypatch):
    async def offline(*args, **kwargs):
        raise httpx.ConnectError("offline")

    monkeypatch.setattr(httpx.AsyncClient, "post", offline)
    hits = [{"text": "甲"}, {"text": "乙"}]
    assert await rerank("问", hits, "model") == (hits, "fallback")
    assert await rerank("问", hits[:1], "model") == (hits[:1], "skipped")
