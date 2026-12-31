"""Isolated knowledge acceptance: offline by default, optional Ollama and pgvector."""

import argparse
import asyncio
import os
import secrets
from contextlib import AsyncExitStack, contextmanager
from io import BytesIO
from tempfile import TemporaryDirectory

import httpx
from docx import Document
from dotenv import dotenv_values

from nanobot.rag_api import AgentSettings, create_app
from nanobot.rag_config import ROOT, load_config
from nanobot.agent.tools import _knowledge_db as db
from nanobot.agent.tools._local_memory import available_gib, wait_for_release


def check(condition, message):
    if not condition:
        raise RuntimeError(message)


async def request(client, method, path, expected=200, **kwargs):
    response = await client.request(method, "/v1/" + path, **kwargs)
    check(response.status_code == expected,
          f"{method} {path} 预期 {expected}，实际 {response.status_code}，请求 ID {response.headers.get('x-request-id')}")
    if path == "agent/chat":
        check(response.headers["x-trace-id"] == response.headers["x-request-id"], "追踪编号不一致")
        print("Trace", response.headers["x-trace-id"], response.headers["server-timing"])
    return response.json()


@contextmanager
def test_index(app, model, enabled):
    if not enabled:
        yield
        return
    # Only the two randomly rooted test workspaces may be cleaned up.
    scopes = [db.digest(f"{app.state.access.workspace(dept) / 'knowledge'}\0{model}")
              for dept in ("研发", "财务")]
    check(not any(db.existing(scope) for scope in scopes), "临时索引空间不为空，停止验收")
    try:
        yield
    finally:
        for scope in scopes:
            db.sync_rank(scope, [], {}, None)
            check(not db.existing(scope), "临时向量未清空")


def verify_index(data, counts):
    actual = tuple(data.get(k) for k in ("indexed", "reused", "removed"))
    print(f"向量存储 {data.get('storage', '未连接')} · 新增/复用/移除 {actual}")
    return data.get("storage") == "pgvector" and actual == counts


async def ask(client, label, expected, persistent=False):
    if not await wait_for_release():
        print(f"{label} · 可用内存不足，跳过生成")
        return False
    question = "根据公司制度，门禁卡在哪个窗口领取？" if expected else "根据公司制度，门禁卡补办费用是多少元？"
    data = await request(client, "POST", "agent/chat", json={"question": question})
    searches = [s for s in data["trace"] if s.get("name") == "knowledge_search"]
    modes = [s.get("mode", "error") for s in searches]
    target = f"{expected} [knowledge/badge.md:1]" if expected else "资料不足。"
    passed = (data["mode"] == "agent" and data["answer"] == target and bool(searches)
              and all(m == "hybrid" for m in modes)
              and (not persistent or all(s.get("storage") == "pgvector" and s.get("reused") == 1
                                         for s in searches))
              and not any(s["stage"] == "low_memory" for s in data["trace"]))
    print(f"{label} · {'通过' if passed else '未通过'} · {modes} · {data['answer']}")
    return passed


async def run(hybrid=False, persistent=False):
    config = load_config()
    settings = AgentSettings(tool_transport="stdio")
    results = []
    if hybrid:
        preset = config.model_presets[config.agents.defaults.model_preset]
        check(preset.provider == "ollama" and config.providers.ollama.api_base == "http://127.0.0.1:11434/v1",
              "联合验收仅允许本地 Ollama")
        check(config.tools.file.knowledge_embedding and config.tools.file.knowledge_memory_guard,
              "请启用向量模型和内存保护")
        print(f"串行验收 · {preset.model} + {config.tools.file.knowledge_embedding} · 可用 GiB {available_gib()}")
    else:
        config.tools.file.knowledge_embedding = ""
    # One document per department. Avoid an extra generation model call for ranking.
    config.tools.file.knowledge_reranker = ""
    with TemporaryDirectory(prefix="nanobot-accept-") as workspace:
        config.agents.defaults.workspace = workspace
        app = create_app(config, settings)
        async with app.router.lifespan_context(app), AsyncExitStack() as stack:
            stack.enter_context(test_index(app, config.tools.file.knowledge_embedding, persistent))
            async def account(name, department=None, role=None):
                client = await stack.enter_async_context(httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1"))
                credentials = {"name": name, "password": secrets.token_urlsafe(24)}
                if name == "admin":
                    app.state.access.set_admin(credentials["password"])
                else:
                    await request(client, "POST", "auth/register", 201, json=dict(credentials, department=department))
                    await request(client, "POST", "auth/login", 403, json=credentials)
                    await request(admin, "PUT", f"admin/users/{name}",
                                  json={"action": "approve", "department": department, "role": role})
                user = await request(client, "POST", "auth/login", json=credentials)
                if role:
                    check(user["department"] == department and user["role"] == role, f"{name} 授权不符")
                return client

            admin = await account("admin")
            editor = await account("writer", "研发", "editor")
            reader = await account("reader", "研发", "reader")
            finance = await account("finance", "财务", "editor")
            print("1/6 通过 · 三名员工审核前均无法登录，批准后各自登录")

            file = "knowledge/document?name=badge.md"
            policy = "研发门禁卡在蓝桥窗口领取。"
            other = "财务门禁卡在银杏窗口领取。"
            doc = Document()
            doc.add_paragraph(policy)
            stream = BytesIO()
            doc.save(stream)
            draft = await request(editor, "POST", "knowledge/extract?format=docx", content=stream.getvalue())
            check(draft["text"].strip() == policy, "DOCX 提取正文不符")
            await request(reader, "GET", file, 404)
            saved = await request(editor, "PUT", file, content=draft["text"].encode())
            await request(finance, "GET", file, 404)
            await request(finance, "PUT", file, content=other.encode())
            preview = await request(reader, "GET", file)
            check(preview["chunks"] and preview["text"].strip() == policy, "研发预览或分块不符")
            print("2/6 通过 · DOCX 草稿未提前入库，两部门分别保存同名文档")

            version = file + "&revision=" + saved["revision"]
            await request(reader, "PUT", version, 403, content=b"blocked")
            await request(reader, "DELETE", version, 403)
            await request(reader, "GET", "admin/audit", 403)

            async def search(client, expected, counts):
                data = await request(client, "POST", "knowledge/search", json={"query": "门禁卡"})
                texts = [hit["text"].strip() for hit in data["hits"]]
                check(texts == expected, f"门禁卡检索预期 {expected}，实际 {texts}")
                if persistent:
                    results.append(verify_index(data, counts))
                if hybrid and expected:
                    print("检索", data.get("mode"), "向量候选", data.get("semantic_hits"), data.get("reason", ""))
                    results.append(data.get("mode") == "hybrid" and data.get("semantic_hits") == 1)

            await search(reader, [policy], (1, 0, 0))
            if hybrid:
                results.append(await ask(reader, "研发只读", policy, persistent))
                results.append(await ask(reader, "无费用依据", None, persistent))
            await search(finance, [other], (1, 0, 0))
            if hybrid:
                results.append(await ask(finance, "财务编辑", other, persistent))
            print("3/6 通过 · 只读越权被拒绝，MCP 切换部门后仅命中本部门原文")

            pending = await request(editor, "DELETE", version, 202)
            number = pending["id"]
            review = f"admin/approvals/{number}"
            approve = {"action": "approve"}
            await request(editor, "POST", review, 403, json=approve)
            queue = await request(admin, "GET", "admin/approvals")
            check(any(row["id"] == number and row["status"] == "pending" and row["department"] == "研发"
                      and row["revision"] == saved["revision"] for row in queue), "审批队列未绑定研发文档版本")
            await search(reader, [policy], (0, 1, 0))
            print("4/6 通过 · 编辑不能自行审批，待审版本仍可检索")

            result = await request(admin, "POST", review, json=approve)
            check(result["status"] == "approved", "删除未获批准")
            await request(admin, "POST", review, 409, json=approve)
            await request(reader, "GET", file, 404)
            await search(reader, [], (0, 0, 1))
            await search(finance, [other], (0, 1, 0))
            print("5/6 通过 · 已删版本不可检索，重复审批被拒绝，财务同名文档保留")

            logs = await request(admin, "GET", "admin/audit")
            events = {(r["actor"], r["operation"], r["target"], r["status"]) for r in logs}
            required = {
                ("writer", "DELETE /v1/knowledge/document", f"{number}/badge.md", 202),
                ("admin", "POST /v1/admin/approvals/{number}", f"{number}/approve", 200),
                ("reader", "GET /v1/admin/audit", "", 403),
            }
            check(required <= events, f"审计缺失 {required - events}")
            check(not any(text in str(logs) for text in (policy, other)), "审计泄露文档正文")
            print("6/6 通过 · 审计可追溯越权、申请和批准，未发现两份制度正文")
    if hybrid:
        print(f"混合检索与模型检查 {sum(results)}/{len(results)}")
        check(all(results), "存在未通过或降级的检索、问答，请核对上方记录")


if __name__ == "__main__":
    os.environ.pop("NANOBOT_RAG_PASSWORD", None)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--hybrid", action="store_true", help="用本地 Ollama 串行验证混合检索和三道问答")
    parser.add_argument("--pgvector", action="store_true", help="使用独立临时目录在项目数据库验收向量复用与删除")
    args = parser.parse_args()
    if args.pgvector:
        password = dotenv_values(ROOT / ".env.rag", interpolate=False).get("NANOBOT_RAG_PASSWORD")
        check(password, "缺少项目 .env.rag 数据库配置")
        os.environ["NANOBOT_RAG_PASSWORD"] = password
    asyncio.run(run(args.hybrid or args.pgvector, args.pgvector))
