"""Scheduling and expanded evaluation invariants."""
import json
import re

import httpx
import pytest

from nanobot.providers.rag_chat import AgentSettings, RagChat, reuse_window
from nanobot.rag_config import load_config
from scripts import eval_bank


def test_guard_thresholds():
    assert not reuse_window(None, True)
    assert not reuse_window(4.49, True)
    assert reuse_window(4.5, False) == "2s"
    assert reuse_window(5.5, False) == "6s"
    assert reuse_window(5, True) == "10s"
    assert not reuse_window(6, False, False)
    assert reuse_window(6, True, False) == "10s"


@pytest.mark.asyncio
async def test_provider_samples_each_call():
    values = []
    def receive(request):
        values.append(json.loads(request.content)["keep_alive"])
        return httpx.Response(200, json={"message":{"content":"ok"}})
    chat = RagChat(load_config(), AgentSettings(), transport=httpx.MockTransport(receive))
    await chat.invoke([])
    readings = iter([6, 4.6, 3])
    chat.burst_keep_alive = lambda: reuse_window(next(readings), False)
    for _ in range(3):
        await chat.invoke([], schema={"type":"object"})
    assert values == [0, "6s", "2s", 0]


def test_existing_bank_is_never_overwritten(tmp_path):
    import sqlite3
    from contextlib import closing

    path = tmp_path / "bank.sqlite3"
    eval_bank.build(path)
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("UPDATE cases SET question='custom' WHERE position=1")
    before = path.read_bytes()
    with pytest.raises(FileExistsError):
        eval_bank.build(path)
    assert path.read_bytes() == before
    with pytest.raises(sqlite3.OperationalError):
        eval_bank.read_bank(tmp_path / "absent.sqlite3")
    assert not (tmp_path / "absent.sqlite3").exists()


def test_extended_gold(tmp_path):
    bank = tmp_path / "eval.sqlite3"
    eval_bank.build(bank)
    eval_bank.build(bank)
    cases, lines = eval_bank.read_bank(bank)
    assert (cases, lines) == eval_bank.source()
    assert len(cases) >= 50
    assert len({c["id"] for c in cases}) == len({c["question"] for c in cases}) == len(cases)
    assert sum("history" in c for c in cases) >= 5
    for case in cases:
        re.compile(case["answer"])
        if "line" in case and len(case["tools"]) == 1:
            assert re.search(case["answer"], lines[case["line"] - 1]), case["id"]
