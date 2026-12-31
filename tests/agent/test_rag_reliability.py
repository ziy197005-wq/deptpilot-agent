import asyncio
import hashlib
import sqlite3
from contextlib import closing
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from nanobot.rag_access import Access, ADMIN
from nanobot.rag_capacity import Capacity
from nanobot.rag_work import work_router
from nanobot.agent.tools._versions import history, inactive
from scripts.archive_rag import archive


def test_recover_after_publish_or_unlink(tmp_path):
    store = Access(tmp_path)
    root = tmp_path/"knowledge"
    root.mkdir()
    doc = root/"test.md"
    revision = hashlib.sha256(b"v1").hexdigest()
    temp = root/".upload-test"
    store.prepare(ADMIN.department, doc.name, revision, "admin", end="2020-01-01", temporary=temp.name)
    doc.write_bytes(b"v1")
    temp.hardlink_to(doc)
    store = Access(tmp_path)
    assert not temp.exists()
    assert doc.name in inactive(root)
    store.reconcile()
    with history(root) as db:
        assert db.execute("SELECT count(*) FROM versions").fetchone()[0]==1
    ticket=store.submit(ADMIN,doc.name,revision)
    store.prepare(ADMIN.department,doc.name,revision,"admin",approval=ticket["id"])
    store=Access(tmp_path)
    assert doc.exists()
    store.prepare(ADMIN.department,doc.name,revision,"admin",approval=ticket["id"])
    doc.unlink()
    with Access(tmp_path).db() as db:
        assert db.execute("SELECT status FROM approvals").fetchone()[0]=="approved"


def test_retention(tmp_path):
    store = Access(tmp_path)
    work_router(store)
    with store.db() as db:
        for state in ("approved","open","lead","admin","resolved"):
            db.execute("INSERT INTO tickets(status,created) VALUES(?,'2020-01-01')",(state,))
    assert archive(store.path)==1
    assert not store.path.with_suffix(".archive.sqlite3").exists()
    assert archive(store.path,apply=True)==1
    assert archive(store.path,apply=True)==0
    root = tmp_path/"knowledge"
    with history(root) as db:
        for name in ["a","b","a"]:
            db.execute("INSERT INTO versions(name,created) VALUES(?,'2020-01-01')",(name,))
    path=store.path.with_name("versions.sqlite3")
    assert archive(path,keep=1,apply=True)==1
    with closing(sqlite3.connect(path.with_suffix(".archive.sqlite3"))) as db:
        assert db.execute("SELECT id FROM versions").fetchall()==[(1,)]
    with history(root) as db:
        assert {r[0] for r in db.execute("SELECT id FROM versions")}=={2,3}


@pytest.mark.asyncio
async def test_timeout_and_cancel():
    cap = Capacity(wait_seconds=.02)
    def chat():
        pass
    req=SimpleNamespace(scope={"endpoint":chat},state=SimpleNamespace())
    async def queued():
        async with cap.enter(req):
            pytest.fail("unexpected entry")
    async with cap.enter(req):
        with pytest.raises(HTTPException) as err:
            await queued()
        assert err.value.status_code==429
        task = asyncio.create_task(queued())
        await asyncio.sleep(0)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert cap.waiting==cap.active==cap.model_waiting==0
