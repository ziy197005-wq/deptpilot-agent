import asyncio

import httpx
import pytest

from nanobot import rag_api
from nanobot.rag_api import AgentSettings, Config, ROOT, create_app


@pytest.fixture
def config(tmp_path):
    cfg = Config.model_validate_json((ROOT / "configs/local-rag.json").read_bytes())
    cfg.agents.defaults.workspace = str(tmp_path / "demo")
    cfg.tools.file.knowledge_embedding = ""
    cfg.tools.file.knowledge_reranker = ""
    docs = tmp_path / "demo/knowledge"
    docs.mkdir(parents=True)
    (docs / "sample.md").write_text("报销期限七天。", encoding="utf-8")
    return cfg


def admin_cookie(app):
    from nanobot.rag_access import Credentials, COOKIE

    access = app.state.access
    if not access.has_admin():
        access.set_admin("test-only-password")
    _, sid = access.login(Credentials(name="admin", password="test-only-password"))
    return {"Cookie": f"{COOKIE}={sid}"}


def client(config, **kwargs):
    app = create_app(config, AgentSettings(**kwargs))
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                             base_url="http://127.0.0.1", headers=admin_cookie(app))


@pytest.mark.asyncio
async def test_metrics_private_bounded_and_correlated(config):
    from nanobot.rag_metrics import Metrics, percentiles

    assert percentiles(range(1, 101)) == dict(p50_ms=50, p95_ms=95, p99_ms=99)
    assert percentiles([])["p99_ms"] is None
    assert Metrics().rows.maxlen == 512
    app = create_app(config, AgentSettings(tool_transport="direct"), offline=True)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                 base_url="http://127.0.0.1", headers=admin_cookie(app)) as c:
        url = "/v1/admin/metrics"
        res = await c.post("/v1/agent/chat", json={"question":"私人报销"},
                           headers={"X-Trace-ID":"user-input"})
        trace = res.headers["X-Trace-ID"]
        assert trace == res.headers["X-Request-ID"] != "user-input"
        assert "retrieval;dur=" in res.headers["Server-Timing"]
        details = (await c.get(url, params={"trace_id":trace})).json()
        assert details["status"] == 200 and details["retrieval"] >= 0
        assert "私人" not in str(details) and "报销" not in str(details)
        assert (await c.get(url)).json()["routes"]["chat"]["ok"] == 1
        assert (await c.get(url+"?trace_id=missing")).status_code == 404
        reader = await member(c, "reader01", "研发", "reader")
        assert (await c.get(url, headers=reader)).status_code == 403


@pytest.mark.asyncio
async def test_chat_shell_keeps_credentials_out_of_public_page(config):
    async with client(config) as c:
        page = await c.get("/chat")
        assert page.status_code == 200 and "Agent 问答" in page.text
        assert "test-only" not in page.text and "__NONCE__" not in page.text
        policy = page.headers["content-security-policy"]
        assert "connect-src 'self'" in policy and "frame-ancestors 'none'" in policy
        nonce = policy.split("script-src 'nonce-")[1].split("'")[0]
        assert page.text.count(f'nonce="{nonce}"') == 2
        assert nonce not in (await c.get("/chat")).text
        del c.headers["Cookie"]
        assert (await c.get("/chat")).headers["location"] == "/login?next=/chat"
        assert (await c.get("/v1/models")).status_code == 401
        assert (await c.post("/v1/agent/chat", json={"question": "hello"})).status_code == 401


@pytest.mark.asyncio
async def test_startup_url_and_local_docs(config):
    async with client(config) as c:
        del c.headers["Cookie"]
        response = await c.get("/", follow_redirects=True)
        assert response.status_code == 200
        assert response.url.path == "/login" and "员工注册" in response.text
        response = await c.get("/docs")
        assert "SwaggerUIBundle" in response.text
        assert "https://" not in response.text
        for asset in ("swagger-ui-bundle.js", "swagger-ui.css"):
            assert f"/docs-assets/{asset}" in response.text
            assert (await c.get(f"/docs-assets/{asset}")).status_code == 200


@pytest.mark.asyncio
async def test_access_and_validation(config):
    async with client(config) as c:
        assert (await c.get("/health")).status_code == 200
        models = await c.get("/v1/models")
        assert models.json()["model"] == "qwen3.5:2b"
        assert "api_key" not in models.text and "test-only" not in models.text
        assert models.headers["X-Request-ID"] and models.headers["Cache-Control"] == "no-store"
        assert (await c.get("/v1/models", headers={"host": "invalid.example"})).status_code == 400
        invalid = await c.post("/v1/knowledge/search", json={"query": "test", "path": "secret-data"})
        assert invalid.status_code == 422 and "secret-data" not in invalid.text
        del c.headers["Cookie"]
        assert (await c.get("/health")).status_code == 200
        assert (await c.get("/v1/models")).status_code == 401
        assert (await c.get("/v1/profiles/demo/memories")).status_code == 401


@pytest.mark.asyncio
async def test_api_lifespan_shares_mcp_across_requests(config, monkeypatch):
    from nanobot.agent.tools import mcp

    config.tools.file.knowledge_memory_guard = False
    connections = []
    connect = mcp.connect_mcp_servers

    async def record(*args, **kwargs):
        result = await connect(*args, **kwargs)
        connections.append(result["business"])
        return result

    monkeypatch.setattr(mcp, "connect_mcp_servers", record)
    app = create_app(config, AgentSettings(tool_transport="stdio"))
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1",
                                     headers=admin_cookie(app)) as c:
            assert not connections
            assert (await c.get("/v1/tools")).status_code == 200
            assert (await c.post("/v1/agent/chat", json={"question":"2+3"})).json()["answer"] == "5"
            assert (await c.put("/v1/knowledge/document?name=new.md", content=b"updated")).status_code == 200
            data = (await c.post("/v1/knowledge/search", json={"query":"updated"})).json()
            assert data["hits"][0]["text"] == "updated"
            assert len(connections) == 1 and connections[0].active_target is not None
    assert connections[0].active_target is None


@pytest.mark.asyncio
async def test_http_to_stdio_mcp(config):
    async with client(config, tool_transport="stdio") as c:
        tools = (await c.get("/v1/tools")).json()
        assert tools["transport"] == "stdio" and len(tools["tools"]) == 2
        response = await c.post("/v1/knowledge/search", json={"query": "报销"})
        assert response.json()["hits"][0]["source"] == "knowledge/sample.md"
        result = await c.post("/v1/tools/department_lookup", json={"department": "财务部"})
        assert result.json()["extension"] == "8203"
    async with client(config, allowed_tools=[]) as c:
        assert (await c.post("/v1/knowledge/search", json={"query": "报销"})).status_code == 403


@pytest.mark.asyncio
async def test_session_and_memory(config, monkeypatch):
    monkeypatch.setattr(rag_api, "room_for_model", lambda: True)
    config.tools.file.knowledge_memory_guard = False
    async with client(config) as c:
        path = "/v1/profiles/alice"
        key = path + "/memories/语言"
        assert (await c.put(key, json={"value": "中文"})).status_code == 200
        assert (await c.get(path + "/memories")).json() == {"语言": "中文"}
        assert (await c.get("/v1/profiles/bob/memories")).json() == {}
        assert (await c.post(path + "/recall", json={"query": "语言"})).json()["notes"] == ["语言：中文"]
        response = await c.post("/v1/agent/chat", json={"question": "3+4", "profile": "alice", "session": "a"})
        assert response.json()["answer"] == "7", response.text
        assert [s["stage"] for s in response.json()["trace"]] == [
            "input", "context", "arithmetic", "save", "output"
        ]
        session = path + "/sessions/a"
        assert len((await c.get(session)).json()["messages"]) == 2
        assert (await c.delete(session)).status_code == 200
        assert (await c.get(session)).json()["messages"] == []
        assert (await c.delete(key)).status_code == 200
        assert (await c.delete(key)).status_code == 404


@pytest.mark.asyncio
async def test_low_memory_and_cloud_boundary(config, monkeypatch):
    monkeypatch.setattr(rag_api, "room_for_model", lambda: False)
    async with client(config) as c:
        result = await c.post("/v1/agent/chat", json={"question": "报销"})
        assert result.json()["mode"] == "retrieval_only"
        assert result.json()["answer"] is None and result.json()["retrieval"]["hits"]
        assert [s["stage"] for s in result.json()["trace"]] == ["input", "low_memory", "tool", "evidence"]
        assert result.json()["trace"][2]["hits"] == 1
    config.model_presets["primary"].provider = "custom"
    async with client(config) as c:
        result = await c.post("/v1/agent/chat", json={"question": "hi", "session": "s"})
        assert result.status_code == 403


@pytest.mark.asyncio
async def test_low_memory_retrieval_modes(config, monkeypatch):
    from nanobot.agent.tools import _local_memory

    config.tools.file.knowledge_embedding = "test"
    calls = []

    async def embed(self, inputs):
        calls.append(inputs)
        return [[1., 0.] for _ in inputs]

    monkeypatch.delenv("NANOBOT_RAG_PASSWORD", raising=False)
    monkeypatch.setattr(rag_api.KnowledgeSearchTool, "_embed", embed)
    async with client(config) as c:
        for free, mode in [(3.2, "hybrid"), (2.7, "bm25_fallback")]:
            monkeypatch.setattr(_local_memory, "available_gib", lambda value=free: value)
            data = (await c.post("/v1/agent/chat", json={"question": "报销", "session": "guard"})).json()
            assert data["mode"] == "retrieval_only" and data["answer"] is None
            assert data["retrieval"]["hits"][0]["line"] == 1
            assert data["trace"][2]["mode"] == mode
            if free < 3:
                assert data["trace"][2]["reason"] == "low_memory"
        assert len(calls) == 1
        assert (await c.get("/v1/profiles/default/sessions/guard")).json()["messages"] == []


@pytest.mark.asyncio
async def test_trace_observes_mcp_without_echoing_payloads(config, monkeypatch):
    from nanobot.providers.base import LLMResponse, ToolCallRequest

    config.tools.file.knowledge_memory_guard = False

    async def invoke(self, messages, **kwargs):
        if kwargs.get("schema"):
            return LLMResponse(content='{"source":1,"department":"","retry":""}')
        return LLMResponse("", [ToolCallRequest("test", "knowledge_search", {"query":"报销"})])

    monkeypatch.setattr(rag_api.RagChat, "invoke", invoke)
    async with client(config, tool_transport="stdio") as c:
        result = (await c.post("/v1/agent/chat", json={"question": "私人问题，报销期限？"})).json()
        assert "七天" in result["answer"]
        trace = result["trace"]
        assert [s["stage"] for s in trace] == ["input", "model", "tool", "review", "output"]
        assert trace[2]["hits"] == 1 and trace[2]["mode"] == "bm25"
        assert all(s["ms"] >= 0 for s in trace[1:-1])
        assert "私人" not in str(trace) and "报销" not in str(trace)


@pytest.mark.asyncio
async def test_lanes_queue_and_recheck(config, monkeypatch):
    started, release = asyncio.Event(), asyncio.Event()
    original = rag_api.KnowledgeSearchTool.execute

    async def slow(self, *args, **kwargs):
        started.set()
        await release.wait()
        return await original(self,*args,**kwargs)

    monkeypatch.setattr(rag_api.KnowledgeSearchTool, "execute", slow)
    app = create_app(config, AgentSettings())
    capacity = app.state.capacity
    capacity.max_waiting = 1
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://localhost",
                                 headers=admin_cookie(app)) as c:
        staff = await member(c,"queue_user","人事","reader")
        path = "/v1/knowledge/search"
        body = {"query":"报销"}
        first = asyncio.create_task(c.post(path,json=body))
        await asyncio.wait_for(started.wait(),5)
        try:
            second = asyncio.create_task(c.post(path,json=body,headers=staff))
            async with asyncio.timeout(3):
                while not capacity.waiting:
                    await asyncio.sleep(.01)
            assert (await c.post("/v1/knowledge/keywords",json=body)).json()["hits"]
            assert (await c.get("/v1/work")).status_code==200
            assert (await c.put("/v1/knowledge/document?name=q.md",content=b"abc")).status_code==429
            assert (await c.post(path,json=body)).headers["retry-after"]=="2"
            assert (await c.post("/v1/auth/logout",headers=staff)).status_code==200
        finally:
            release.set()
        assert (await first).status_code==200
        assert (await second).status_code==401
        assert capacity.active==capacity.waiting==0


@pytest.mark.asyncio
async def test_audit_db_fault_and_recovery(config, monkeypatch):
    import sqlite3
    app = create_app(config, AgentSettings())
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://localhost",
                                 headers=admin_cookie(app)) as c:
        def fault(*args):
            raise sqlite3.OperationalError("sensitive")
        with monkeypatch.context() as m:
            m.setattr(app.state.access,"audit",fault)
            r=await c.post("/v1/work",json={"kind":"gap","detail":"issue"})
            assert r.status_code==201 and r.headers["X-Audit-Status"]=="unavailable"
        assert (await c.get("/health")).json()["audit_failures"]==1
        assert len((await c.get("/v1/work")).json()["items"])==1


@pytest.mark.asyncio
async def test_model_failure_releases_capacity(config, monkeypatch):
    from nanobot.providers.base import LLMResponse
    config.tools.file.knowledge_memory_guard=False
    async def failure(*args, **kwargs):
        raise httpx.ConnectError("sensitive")
    async def healthy(*args, **kwargs):
        return LLMResponse(content='{"source":1}')
    async with client(config) as c:
        body={"question":"报销期限", "policy_only":True}
        monkeypatch.setattr(rag_api.RagChat,"invoke",failure)
        failed=await c.post("/v1/agent/chat",json=body)
        assert failed.status_code in (502,503) and "sensitive" not in failed.text
        monkeypatch.setattr(rag_api.RagChat,"invoke",healthy)
        assert "七天" in (await c.post("/v1/agent/chat",json=body)).json()["answer"]


@pytest.mark.asyncio
async def test_busy_and_recovery(config, monkeypatch):
    started, resume = asyncio.Event(), asyncio.Event()

    async def slow(*args, **kwargs):
        started.set()
        await resume.wait()
        raise RuntimeError("private error")

    monkeypatch.setattr(rag_api.KnowledgeSearchTool, "execute", slow)
    async with client(config) as c:
        task = asyncio.create_task(c.post("/v1/knowledge/search", json={"query": "公司"}))
        await asyncio.wait_for(started.wait(), 5)
        try:
            assert (await c.get("/health")).json()["busy"]
            assert (await c.get("/v1/tools")).status_code == 429
        finally:
            resume.set()
        failed = await task
        assert failed.status_code == 502 and "private error" not in failed.text
        assert (await c.get("/v1/tools")).status_code == 200


@pytest.mark.asyncio
async def test_knowledge_lifecycle(config):
    path = "/v1/knowledge/document"
    params = {"name": "门禁制度.md"}
    async with client(config) as c:
        page = await c.get("/knowledge")
        assert "知识库管理" in page.text and "test-only" not in page.text
        data = ("入职工牌\n" + "甲" * 501).encode()
        saved = await c.put(path, params=params, content=data)
        assert saved.status_code == 200, saved.text
        assert (await c.put(path, params=params, content=b"x")).status_code == 409
        doc = (await c.get(path, params=params)).json()
        assert [x["line"] for x in doc["chunks"]] == [1, 2, 2]
        assert len(doc["chunks"][-1]["text"]) == 51
        assert (await c.get(path+"s")).json()["chunks"] == 4
        assert (await c.post("/v1/knowledge/search", json={"query":"工牌"})).json()["hits"]
        params["revision"] = doc["revision"]
        update = await c.put(path, params=params, content="领取钥匙".encode())
        assert update.status_code == 200
        assert (await c.delete(path, params=params)).status_code == 409
        assert not (await c.post("/v1/knowledge/keywords", json={"query":"工牌"})).json()["hits"]
        assert (await c.post("/v1/knowledge/keywords", json={"query":"钥匙"})).json()["hits"]
        params["revision"] = update.json()["revision"]
        pending = await c.delete(path, params=params)
        assert pending.status_code == 202
        assert (await c.get(path, params=params)).status_code == 200
        review = "/v1/admin/approvals/" + str(pending.json()["id"])
        assert (await c.post(review, json={"action":"approve"})).status_code == 200
        assert (await c.post(review, json={"action":"approve"})).status_code == 409
        assert not (await c.post("/v1/knowledge/search", json={"query":"钥匙"})).json()["hits"]


@pytest.mark.asyncio
async def test_knowledge_limits(config):
    path = "/v1/knowledge/document"
    async with client(config, allowed_tools=[]) as c:
        assert (await c.get(path+"s")).status_code == 403
    async with client(config) as c:
        for name in ("../escape.md", "a\\escape.md", ".env.md", "doc:alt.txt", "nul.md", "a.py"):
            assert (await c.put(path, params={"name":name}, content=b"x")).status_code == 422
        for body, code in [(b"", 422), (b"\xff", 422), (b"x\0", 422), (b"x"*262145, 413), (b"x\n"*5000, 413)]:
            assert (await c.put(path, params={"name":"new.txt"}, content=body)).status_code == code
        del c.headers["Cookie"]
        assert (await c.put(path, params={"name":"new.txt"}, content=b"ok")).status_code == 401
        assert (await c.get(path+"s")).status_code == 401
        assert (await c.post("/v1/knowledge/sync")).status_code == 401


@pytest.mark.asyncio
async def test_manual_sync(config, monkeypatch):
    from nanobot.agent.tools import _knowledge_db as db
    from nanobot import rag_knowledge

    config.tools.file.knowledge_embedding = "test"
    monkeypatch.setenv("NANOBOT_RAG_PASSWORD", "dummy")
    monkeypatch.setattr(rag_knowledge, "room_for_model", lambda **kw: False)
    monkeypatch.setattr(db, "existing", lambda scope: {"stale"})
    batches = []

    async def embed(self, inputs):
        batches.append(inputs)
        return [[1.] + [0.] * 1023 for _ in inputs]

    def sync(scope, keys, additions, query, min_similarity):
        assert query is None and len(keys) == len(additions) == 1
        return []

    monkeypatch.setattr(db, "sync_rank", sync)
    monkeypatch.setattr(rag_api.KnowledgeSearchTool, "_embed", embed)
    async with client(config) as c:
        assert (await c.post("/v1/knowledge/sync")).status_code == 503
        monkeypatch.setattr(rag_knowledge, "room_for_model", lambda **kw: True)
        result = await c.post("/v1/knowledge/sync")
        assert result.json() == {"storage":"pgvector", "indexed":1, "reused":0, "removed":1}
        assert batches == [["报销期限七天。"]]


@pytest.mark.asyncio
async def test_import_drafts_and_duplicates(config):
    from io import BytesIO

    from docx import Document
    from pypdf import PdfWriter
    from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

    doc = Document()
    doc.add_paragraph("工牌登记")
    doc.add_table(rows=1, cols=2).rows[0].cells[0].text = "行政部"
    word = BytesIO()
    doc.save(word)
    pdf = PdfWriter()
    page = pdf.add_blank_page(width=400, height=400)
    blank = BytesIO()
    pdf.write(blank)
    font = DictionaryObject({NameObject("/Type"): NameObject("/Font"),
                             NameObject("/Subtype"): NameObject("/Type1"),
                             NameObject("/BaseFont"): NameObject("/Helvetica")})
    page[NameObject("/Resources")] = DictionaryObject({
        NameObject("/Font"): DictionaryObject({NameObject("/F1"): font})})
    stream = DecodedStreamObject()
    stream.set_data(b"BT /F1 12 Tf 10 100 Td (Policy text) Tj ET")
    page[NameObject("/Contents")] = stream
    printed = BytesIO()
    pdf.write(printed)
    path = "/v1/knowledge/extract?format="
    async with client(config) as c:
        draft = (await c.post(path + "docx", content=word.getvalue())).json()["text"]
        assert "工牌登记" in draft and "行政部" in draft
        text = (await c.post(path + "pdf", content=printed.getvalue())).json()["text"]
        assert "# Page 1" in text and "Policy text" in text
        assert (await c.post(path + "pdf", content=blank.getvalue())).status_code == 422
        assert (await c.post(path + "docx", content=b"corrupt")).status_code == 422
        assert len((await c.get("/v1/knowledge/documents")).json()["items"]) == 1
        dest = "/v1/knowledge/document?name="
        assert (await c.put(dest + "one.txt", content=draft.encode())).status_code == 200
        duplicate = draft.replace("\n", "\r\n").encode() + b"\n"
        assert (await c.put(dest + "two.md", content=duplicate)).status_code == 409
        del c.headers["Cookie"]
        assert (await c.post(path + "pdf", content=printed.getvalue())).status_code == 401


@pytest.mark.asyncio
async def test_heading_context_and_configured_overlap(config):
    config.tools.file.knowledge_chunk_size = 64
    config.tools.file.knowledge_chunk_overlap = 8
    doc = "# 门禁\n## 补办\n" + "甲" * 65 + "\n# 其他\n测试"
    async with client(config) as c:
        url = "/v1/knowledge/document?name=guide.md"
        assert (await c.put(url, content=doc.encode())).status_code == 200
        chunks = (await c.get(url)).json()["chunks"]
        assert [len(h["text"]) for h in chunks] == [64, 9, 2]
        assert [h["section"] for h in chunks] == ["门禁 / 补办", "门禁 / 补办", "其他"]
        for endpoint in ("keywords", "search"):
            hits = (await c.post("/v1/knowledge/" + endpoint, json={"query": "补办"})).json()["hits"]
            assert all(h["line"] == 3 for h in hits)
            if endpoint == "keywords":
                assert len(hits) == 2
            else:
                assert len(hits) == 1 and hits[0]["expanded"] and hits[0]["text"] == "甲" * 65


async def sign_in(c, name):
    response = await c.post("/v1/auth/login", headers={"Cookie": ""},
                            json={"name": name, "password": "test-user-password"})
    assert response.status_code == 200
    c.cookies.clear()
    return {"Cookie": response.headers["set-cookie"].split(";")[0]}


async def member(c, name, department, role):
    result = await c.post("/v1/auth/register", json={"name": name, "department": department,
                                                     "password": "test-user-password"})
    assert result.status_code == 201
    result = await c.put("/v1/admin/users/" + name,
                         json={"department": department, "role": role, "action": "approve"})
    assert result.status_code == 200
    return await sign_in(c, name)


@pytest.mark.asyncio
async def test_department_and_role_isolation_with_real_mcp(config, monkeypatch):
    app = create_app(config, AgentSettings(tool_transport="stdio"))
    async with app.router.lifespan_context(app), httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://localhost",
        headers=admin_cookie(app)
    ) as c:
        writer = await member(c, "alice", "研发", "editor")
        reader = await member(c, "bob", "研发", "reader")
        other = await member(c, "eve", "财务", "editor")
        file = "/v1/knowledge/document?name=policy.txt"
        assert (await c.put(file, content=b"classified", headers=writer)).status_code == 200
        assert (await c.get(file, headers=reader)).json()["text"] == "classified"
        assert (await c.get(file, headers=other)).status_code == 404
        assert (await c.put(file, content=b"blocked", headers=reader)).status_code == 403
        assert (await c.post("/v1/knowledge/sync", headers=reader)).status_code == 403
        assert (await c.get("/v1/admin/users", headers=writer)).status_code == 403
        assert (await c.get("/v1/admin/audit", headers=reader)).status_code == 403
        search = "/v1/knowledge/search"
        assert (await c.post(search, json={"query":"classified"}, headers=writer)).json()["hits"]
        assert not (await c.post(search, json={"query":"classified"}, headers=other)).json()["hits"]
        tools = (await c.get("/v1/tools", headers=reader)).json()["tools"]
        assert [t["function"]["name"] for t in tools] == ["knowledge_search"]
        lookup = "/v1/tools/department_lookup"
        assert (await c.post(lookup, json={"department":"财务部"}, headers=reader)).status_code == 403
        monkeypatch.setattr(rag_api, "room_for_model", lambda: False)
        data = await c.post("/v1/agent/chat", json={"question":"classified"}, headers=reader)
        assert data.json()["retrieval"]["hits"][0]["text"] == "classified"
        assert (await c.post(lookup, json={"department":"财务部"}, headers=writer)).status_code == 200
        notes = "/v1/profiles/same/memories"
        await c.put(notes + "/key", json={"value":"private-note"}, headers=writer)
        assert (await c.get(notes, headers=reader)).json() == {}
        assert (await c.get(notes, headers=writer)).json()["key"] == "private-note"
        logs = await c.get("/v1/admin/audit")
        assert "private-note" not in logs.text and "classified" not in logs.text
        assert any(r["operation"] == "PUT /v1/profiles/{profile}/memories/{key}" for r in logs.json())
        assert any(r["operation"] == "POST /v1/auth/login" for r in logs.json())
        assert "PUT /v1/profiles/same/memories/key" not in logs.text
        assert writer["Cookie"].split("=",1)[1] not in logs.text
        assert any(r["actor"] == "bob" and r["status"] == 403 for r in logs.json())
        assert any(r["tools"] == "knowledge_search" and r["department"] == "研发" for r in logs.json())


@pytest.mark.asyncio
async def test_role_change_and_personal_history(config):
    config.tools.file.knowledge_memory_guard = False
    async with client(config) as c:
        user = await member(c, "li", "人事", "reader")
        peer = await member(c, "wang", "人事", "editor")
        url = "/v1/admin/users/li"
        change = {"role": "editor", "department": "人事", "action": "update"}
        assert (await c.put(url, json=change, headers=user)).status_code == 403
        assert (await c.put(url, json=dict(change, role="admin"))).status_code == 422
        assert (await c.put(url, json=change)).status_code == 200
        assert (await c.get("/v1/models", headers=user)).status_code == 401
        user = await sign_in(c, "li")
        assert (await c.get("/v1/models", headers=user)).json()["user"]["role"] == "editor"
        result = await c.post("/v1/agent/chat", headers=user, json={"question":"2+3", "session":"a"})
        assert result.json()["answer"] == "5"
        history = "/v1/profiles/default/sessions/a"
        assert (await c.get(history, headers=peer)).json()["messages"] == []
        assert (await c.get(history)).json()["messages"] == []
        assert (await c.post(url+"/reset")).status_code == 200
        assert (await c.get(history, headers=user)).status_code == 401
        updated = await member(c, "li", "人事", "editor")
        assert len((await c.get(history, headers=updated)).json()["messages"]) == 2
        for endpoint in ("users", "audit"):
            page = (await c.get("/v1/admin/" + endpoint)).text
            assert "test-user-password" not in page and "password_hash" not in page
        assert (await c.put(url, json=dict(change, role="reader"))).status_code == 200
        updated = await sign_in(c, "li")
        assert (await c.put("/v1/knowledge/document?name=doc.md", content=b"x", headers=updated)).status_code == 403


def test_existing_pending_approval_survives_upgrade(tmp_path):
    import sqlite3
    from contextlib import closing
    from nanobot.rag_access import Access

    folder = tmp_path / ".rag-state"
    folder.mkdir()
    with closing(sqlite3.connect(folder / "access.sqlite3")) as db:
        db.executescript("""
            CREATE TABLE approvals (id INTEGER PRIMARY KEY, actor TEXT, department TEXT, document TEXT,
                revision TEXT, created TEXT DEFAULT CURRENT_TIMESTAMP, status TEXT DEFAULT 'pending');
            INSERT INTO approvals(actor,department,document,revision) VALUES('keeper','研发','demo.md','v1');
        """)
    for _ in range(2):
        with Access(tmp_path).db() as db:
            row = db.execute("SELECT * FROM approvals WHERE id=1").fetchone()
            assert row["reason"] == "" and row["status"] == "pending" and row["revision"] == "v1"


@pytest.mark.asyncio
async def test_unchanged_permissions_preserve_session_and_review(config):
    async with client(config) as c:
        editor = await member(c, "keeper", "研发", "editor")
        file = "/v1/knowledge/document?name=demo.md"
        saved = await c.put(file, content=b"draft", headers=editor)
        version = file + "&revision=" + saved.json()["revision"]
        for reason in ("   ", "x" * 161):
            invalid = await c.request("DELETE", version, headers=editor, json={"reason":reason})
            assert invalid.status_code == 422
        pending = await c.request("DELETE", version, headers=editor, json={"reason":"制度已合并"})
        assert pending.status_code == 202
        result = await c.put("/v1/admin/users/keeper", json={
            "action":"update", "department":"研发", "role":"editor"})
        assert result.status_code == 200
        assert (await c.get(file, headers=editor)).status_code == 200
        assert (await c.delete(version, headers=editor)).json() == pending.json()
        item = (await c.get("/v1/admin/approvals")).json()[0]
        assert item["status"] == "pending" and item["reason"] == "制度已合并"
        assert (await c.get("/v1/admin/approvals", headers=editor)).status_code == 403
        for _ in range(102):
            await c.get("/v1/models")
        audit = await c.get("/v1/admin/audit", params={"q":"demo.md"})
        assert len(audit.json()) >= 2 and all("demo.md" in r["target"] for r in audit.json())
        assert "制度已合并" not in (await c.get("/v1/admin/audit?q=keeper")).text
        assert (await c.get("/v1/admin/audit?q=%25")).json() == []
        assert (await c.get("/v1/admin/audit?errors=true")).json()[0]["status"] == 403


@pytest.mark.asyncio
async def test_department_work_and_versions(config):
    async with client(config,tool_transport="direct") as c:
        staff = await member(c,"alice","研发","editor")
        lead = await member(c,"bob","研发","reader")
        other = await member(c,"zoe","财务","editor")
        url="/v1/work"
        assert (await c.put("/v1/admin/lead/bob?enabled=true",headers=staff)).status_code == 403
        assert (await c.put("/v1/admin/lead/bob?enabled=true")).status_code == 200
        for body in (dict(kind="expense",cents=1001),dict(kind="leave",start="2027-03-01",end="2027-03-02")):
            response=await c.post(url,json=dict(body,detail="申请测试"),headers=staff)
            assert response.status_code == 201
            path=url+"/"+str(response.json()["id"])
            yes={"action":"approve"}
            assert (await c.post(path,json=yes)).status_code == 409
            assert (await c.post(path,json=yes,headers=staff)).status_code == 409
            assert (await c.post(path,json=yes,headers=other)).status_code == 404
            assert (await c.post(path,json=yes,headers=lead)).json()["status"]=="admin"
            assert (await c.post(path,json=yes)).json()["status"]=="approved"
            assert (await c.post(path,json=yes)).status_code == 409
        gap=await c.post(url,json={"kind":"gap","detail":"缺少补贴制度"},headers=staff)
        path=url+"/"+str(gap.json()["id"])
        assert "补贴" not in (await c.get(url,headers=lead)).text
        assert (await c.post(path,json={"action":"resolve","note":"补充完成"})).status_code==200
        assert (await c.post(path,json={"action":"reopen"},headers=staff)).status_code==200
        assert "补贴" not in (await c.get("/v1/admin/audit")).text
        file="/v1/knowledge/document?name=policy.md"
        old=await c.put(file+"&end=2000-01-01",content=b"badge",headers=staff)
        assert (await c.get(file,headers=lead)).status_code==403
        search="/v1/knowledge/keywords"
        assert not (await c.post(search,json={"query":"badge"},headers=lead)).json()["hits"]
        versions="/v1/knowledge/versions"
        assert (await c.get(versions,headers=lead)).status_code==403
        assert (await c.get(versions,headers=other)).json()==[]
        draft=(await c.get(versions+"?number=1",headers=staff)).json()
        assert (await c.put(file+"&revision="+old.json()["revision"],content=draft["text"],headers=staff)).status_code==200
        assert (await c.post(search,json={"query":"badge"},headers=lead)).json()["hits"]


@pytest.mark.asyncio
async def test_policy_requires_document_even_with_native_strategy(config, monkeypatch):
    from nanobot.providers.base import LLMResponse
    config.tools.file.knowledge_memory_guard = False

    async def invoke(self, messages, **kwargs):
        assert kwargs.get("schema")
        return LLMResponse(content='{"source":1}')

    monkeypatch.setattr(rag_api.RagChat, "invoke", invoke)
    async with client(config, strategy="native", tool_transport="direct", max_query_rewrites=0) as c:
        body = {"question":"报销期限", "policy_only": True}
        assert (await c.post("/v1/agent/chat", json=dict(body, session="private"))).status_code == 422
        response = await c.post("/v1/agent/chat", json=body)
        assert response.status_code == 200
        assert response.json()["answer"] == "报销期限七天。 [knowledge/sample.md:1]"
        assert response.json()["tools"] == ["knowledge_search"]
        repeated = (await c.post("/v1/agent/chat", json=body)).json()
        assert any(step["stage"]=="review_cache" for step in repeated["trace"])
        path="/v1/knowledge/document?name=sample.md"
        revision=(await c.get(path)).json()["revision"]
        (await c.put(path+"&revision="+revision,content="报销期限五天。".encode())).raise_for_status()
        changed=(await c.post("/v1/agent/chat", json=body)).json()
        assert "五天" in changed["answer"] and all(s["stage"]!="review_cache" for s in changed["trace"])
        body["question"] = "XYZXYZ"
        assert (await c.post("/v1/agent/chat", json=body)).json()["answer"] == "资料不足。"


@pytest.mark.asyncio
async def test_approval_revocation_persistence_and_expiry(config):
    file = "/v1/knowledge/document?name=policy.txt"
    async with client(config) as c:
        editor = await member(c, "editor1", "行政", "editor")
        reader = await member(c, "reader1", "行政", "reader")
        saved = await c.put(file, content=b"first", headers=editor)
        version = file + "&revision=" + saved.json()["revision"]
        assert (await c.delete(version, headers=reader)).status_code == 403
        pending = (await c.delete(version, headers=editor)).json()
        assert (await c.delete(version, headers=editor)).json() == pending
        review = "/v1/admin/approvals/" + str(pending["id"])
        assert (await c.post(review, json={"action":"approve"}, headers=editor)).status_code == 403
    async with client(config) as c:
        saved = await c.put(version, content=b"second", headers=editor)
        assert (await c.post(review, json={"action":"approve"})).status_code == 409
        assert (await c.get(file, headers=reader)).json()["text"] == "second"
        version = file + "&revision=" + saved.json()["revision"]
        for kind in ["reject", "expire", "disable"]:
            pending = (await c.delete(version, headers=editor)).json()
            review = "/v1/admin/approvals/" + str(pending["id"])
            if kind == "reject":
                assert (await c.post(review, json={"action":"reject"})).json()["status"] == "rejected"
            elif kind == "expire":
                import sqlite3
                from contextlib import closing
                from pathlib import Path
                with closing(sqlite3.connect(Path(config.agents.defaults.workspace)/".rag-state/access.sqlite3")) as db:
                    db.execute("UPDATE approvals SET created='2000-01-01' WHERE status='pending'")
                    db.commit()
            else:
                assert (await c.post("/v1/admin/users/editor1/disable")).status_code == 200
                assert (await c.get(file, headers=editor)).status_code == 401
            assert (await c.post(review, json={"action":"approve"})).status_code == 409
        assert (await c.get(file, headers=reader)).json()["text"] == "second"


@pytest.mark.asyncio
async def test_employee_registration_review_and_logout(config):
    async with client(config) as c:
        register, login = "/v1/auth/register", "/v1/auth/login"
        user = {"name": "staff", "password": "staff-password"}
        body = dict(user, department="研发")
        url = "/v1/admin/users/staff"
        assert (await c.post(register, json=dict(body, role="admin"))).status_code == 422
        assert (await c.post(register, json=dict(body, name="Admin"))).status_code == 422
        assert (await c.post(register, json=body, headers={"Origin": "https://other.test"})).status_code == 403
        assert (await c.post(register, json=body)).json() == {"status": "pending"}
        assert (await c.post(register, json=body)).status_code == 409
        assert (await c.post(login, json=user)).status_code == 403
        assert (await c.post(url + "/reject")).status_code == 200
        change = {"action": "approve", "role": "reader", "department": "人事"}
        assert (await c.put(url, json=change)).status_code == 409
        assert (await c.post(url + "/reset")).status_code == 200
        assert (await c.post(register, json=body)).status_code == 201
        assert (await c.put(url, json=change)).status_code == 200
        del c.headers["Cookie"]
        assert (await c.get("/v1/models", headers={"Authorization": "Bearer obsolete"})).status_code == 401
        response = await c.post(login, json=user)
        assert response.json() == {"name": "staff", "department": "人事", "role": "reader"}
        cookie = response.headers["set-cookie"]
        assert "HttpOnly" in cookie and "SameSite=strict" in cookie and "Max-Age=28800" in cookie
        assert (await c.get("/admin")).headers["location"] == "/chat"
        assert (await c.post("/v1/auth/logout")).status_code == 200
        replay = {"Cookie": cookie.split(";")[0]}
        assert (await c.get("/v1/models", headers=replay)).status_code == 401


@pytest.mark.asyncio
async def test_session_expiry_disable_enable_and_transfer(config):
    app = create_app(config, AgentSettings())
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1",
                                 headers=admin_cookie(app)) as c:
        url = "/v1/admin/users/employee"
        old = await member(c, "employee", "研发", "editor")
        with app.state.access.db() as db:
            db.execute("UPDATE sessions SET expires=0 WHERE name='employee'")
        assert (await c.get("/v1/models", headers=old)).status_code == 401
        current = await sign_in(c, "employee")
        assert (await c.post(url + "/disable")).status_code == 200
        assert (await c.get("/v1/models", headers=current)).status_code == 401
        assert (await c.put(url, json={"action":"enable","department":"人事","role":"reader"})).status_code == 200
        assert (await c.get("/v1/models", headers=current)).status_code == 401
        new = await sign_in(c, "employee")
        assert (await c.get("/v1/models", headers=new)).json()["user"]["department"] == "人事"
        app.state.access.set_admin("new-admin-password")
        assert (await c.get("/v1/admin/users")).status_code == 401


def test_legacy_employee_upgrade(tmp_path):
    import sqlite3

    from nanobot.rag_access import Access

    state = tmp_path / ".rag-state"
    state.mkdir()
    db = sqlite3.connect(state / "access.sqlite3")
    db.executescript("""
        CREATE TABLE members(name TEXT PRIMARY KEY, department TEXT, role TEXT, token_hash TEXT, active INTEGER);
        INSERT INTO members VALUES('old','研发','editor','obsolete',1),('locked','研发','reader','unused',0);
    """)
    db.close()
    access = Access(tmp_path)
    assert not access.has_admin()
    access.set_admin("new-admin-password")
    with Access(tmp_path).db() as db:
        assert "token_hash" not in {r["name"] for r in db.execute("PRAGMA table_info(members)")}
        assert dict(db.execute("SELECT name,status FROM members")) == {
            "admin": "active", "old": "reset", "locked": "disabled"}
        assert db.execute("SELECT password_hash FROM members WHERE name='old'").fetchone()[0] is None
