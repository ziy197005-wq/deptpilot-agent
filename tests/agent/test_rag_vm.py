import os
import subprocess
import sys
import tarfile
import tomllib

import httpx
import pytest

from nanobot.rag_access import Access, Credentials
from nanobot.rag_api import local_app
from scripts.package_vm import package
from scripts.vm_data import snapshot


@pytest.mark.asyncio
async def test_offline_vm_and_restore(tmp_path, monkeypatch):
    data = tmp_path / "data"
    monkeypatch.setenv("NANOBOT_RAG_DATA", str(data))
    monkeypatch.setenv("NANOBOT_RAG_OFFLINE", "1")
    monkeypatch.setattr("nanobot.rag_api.load_dotenv", lambda *a, **kw: None)
    app = local_app()
    credentials = {"name": "admin", "password": "vm-test-password"}
    app.state.access.set_admin(credentials["password"])
    async with app.router.lifespan_context(app), httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1"
    ) as c:
        assert (await c.get("/health")).json()["offline"]
        assert (await c.post("/v1/auth/login", json=credentials)).status_code == 200
        models = (await c.get("/v1/models")).json()
        assert models["offline"] and not models["embedding"] and not models["reranker"]
        file = "/v1/knowledge/document?name=policy.md"
        saved = (await c.put(file, content=b"badge policy")).json()
        result = (await c.post("/v1/agent/chat", json={"question": "badge"})).json()
        assert result["reason"] == "offline" and result["answer"] is None
        stats = (await c.get("/v1/admin/metrics")).json()["routes"]["chat"]
        assert stats["retrieval_only"] == 1 and stats["timings"]["retrieval"]["n"] == 1
        assert result["retrieval"]["hits"][0]["text"] == "badge policy"
        assert (await c.delete(file + "&revision=" + saved["revision"])).status_code == 202
    backup = tmp_path / "backup"
    restored = tmp_path / "restored"
    snapshot(data, backup)
    snapshot(backup, restored)
    with pytest.raises(ValueError):
        snapshot(backup, data)
    assert (restored / "workspace/knowledge/policy.md").read_bytes() == b"badge policy"
    store = Access(restored / "workspace")
    with store.db() as db:
        assert not db.execute("SELECT * FROM sessions").fetchall()
        assert db.execute("SELECT status FROM approvals").fetchone()[0] == "revoked"
    assert store.login(Credentials(**credentials))[0].role == "admin"
    with app.state.access.db() as db:
        assert db.execute("SELECT status FROM approvals").fetchone()[0] == "pending"


def test_release_contains_no_runtime_state(tmp_path):
    bundle = tmp_path / "vm.tar.gz"
    package(bundle)
    with tarfile.open(bundle) as archive:
        names = archive.getnames()
        assert "nanobot/nanobot/rag_login.html" in names
        assert "nanobot/deploy/vm.sh" in names
        assert "nanobot/docs/README.md" in names
        assert "nanobot/nanobot/rag_tools.py" in names
        assert "nanobot/scripts/eval_bank.py" in names and "nanobot/scripts/eval_agent.py" in names
        assert "nanobot/nanobot/agent/runner.py" in names
        assert "nanobot/nanobot/providers/rag_chat.py" in names
        assert not any(name.startswith(("nanobot/nanobot/webui/", "nanobot/nanobot/cli/")) for name in names)
        project = tomllib.loads(archive.extractfile("nanobot/pyproject.toml").read().decode())["project"]
        assert "scripts" not in project
        assert not any(part in name for name in names for part in (
            ".env", ".rag-state", ".departments", ".venv", "examples/", ".sqlite3", ".pem"))
        archive.extractall(tmp_path, filter="data")

    # A test against the checkout can miss imports accidentally excluded from the tarball.
    root = tmp_path / "nanobot"
    env = dict(os.environ, PYTHONUTF8="1", LOGURU_LEVEL="WARNING", PYTHONPATH=str(root))
    result = subprocess.run(
        [sys.executable, "-m", "scripts.accept_knowledge"], cwd=root, env=env,
        capture_output=True, text=True, encoding="utf-8", timeout=120,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "6/6" in result.stdout
