"""Department-scoped, loopback-only HTTP API for the local Agent project."""
import asyncio
import json
import os
import secrets
import sqlite3
from contextlib import asynccontextmanager
from pathlib import Path
from dataclasses import asdict
from time import perf_counter
from typing import Annotated

from dotenv import load_dotenv
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi_offline import FastAPIOffline
from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from starlette.middleware.trustedhost import TrustedHostMiddleware

from nanobot.agent.rag_memory import LocalMemory
from nanobot.rag_work import work_router
from nanobot.rag_capacity import Capacity
from nanobot.agent.rag_runtime import ROOT, LocalProvider, RunTrace, run
from nanobot.agent.tools._local_memory import available_gib, room_for_model
from nanobot.agent.tools.context import ToolContext
from nanobot.agent.tools.knowledge import KnowledgeSearchTool
from nanobot.config.schema import Config
from nanobot.rag_config import load_config
from nanobot.providers.rag_chat import AgentSettings, RagChat, reuse_window
from nanobot.rag_tools import ToolSession, business_tools
from nanobot.rag_knowledge import Search, knowledge_router
from nanobot.rag_metrics import Metrics
from nanobot.rag_access import Access, account_router, admin_router, ADMIN, require_admin

Name = Annotated[str, StringConstraints(pattern=r"^[a-zA-Z0-9_一-鿿-]{1,64}$")]


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Chat(Input):
    question: str = Field(min_length=1, max_length=2000)
    policy_only: bool = False
    profile: Name | None = None
    session: Name | None = None


class Note(Input):
    value: str = Field(min_length=1, max_length=240)


class Department(Input):
    department: str = Field(min_length=1, max_length=40)


def create_app(config: Config, settings: AgentSettings, *, offline: bool = False):
    if offline:
        config = config.model_copy(deep=True)
        config.tools.file.knowledge_embedding = ""
        config.tools.file.knowledge_reranker = ""
    session = None
    reviews = {}
    running = False
    single_model = (not offline and config.tools.file.knowledge_memory_guard
                    and not config.tools.file.knowledge_embedding and not config.tools.file.knowledge_reranker)

    @asynccontextmanager
    async def lifespan(app):
        nonlocal session, running
        running = True
        try:
            if settings.prewarm and single_model and preset.provider=="ollama" and (available_gib() or 0)>=5:
                app.state.prewarmed = await RagChat(config,settings).prewarm()
            yield
        finally:
            running = False
            if session:
                await session.aclose()
                session = None

    app = FastAPIOffline(title="Nanobot 本地 Agent 服务", version="1.0", redoc_url=None, lifespan=lifespan,
                         description="[打开 Nanobot 问答页](/chat) · [知识库管理](/knowledge) · [管理控制台](/admin)",
                         static_url="/docs-assets", swagger_ui_parameters={"validatorUrl": None})
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])
    preset = config.model_presets[config.agents.defaults.model_preset]
    workspace = ROOT / config.agents.defaults.workspace
    access = Access(workspace)
    metrics = Metrics()
    capacity = app.state.capacity = Capacity()
    app.state.access = access

    async def auth(request: Request):
        user = request.state.user = access.authenticate(request)
        request.state.settings = user.tools(settings)
        request.state.ctx = ToolContext(config=config.tools, workspace=str(access.workspace(user.department)))

    async def tools_for(request):
        nonlocal session
        ctx, policy = request.state.ctx, request.state.settings
        if not running or policy.tool_transport != "stdio":
            return None
        if session and (session.ctx != ctx or session.settings != policy):
            await session.aclose()
            session = None
        if session is None:
            session = ToolSession(ctx, policy)
        return session

    def memory_for(request, profile, session_id=None):
        return LocalMemory(Path(request.state.ctx.workspace), request.state.user.profile(profile), session_id)

    async def admitted(request: Request):
        async with capacity.enter(request):
            if access.pending_file:
                access.reconcile()
            if getattr(request.state,"queued",False):
                await auth(request)
            try:
                async with asyncio.timeout(180):
                    yield
            except TimeoutError as exc:
                raise HTTPException(504, "服务调用超时") from exc

    @app.middleware("http")
    async def measure(request: Request, call_next):
        started = perf_counter()
        request_id = secrets.token_hex(8)
        try:
            origin = request.headers.get("origin")
            if request.method not in ("GET", "HEAD", "OPTIONS") and (
                (origin and origin != str(request.base_url).rstrip("/")) or
                request.headers.get("sec-fetch-site") in {"cross-site", "same-site"}
            ):
                response = JSONResponse({"detail":"请从本站发起请求"}, status_code=403)
            else:
                response = await call_next(request)
        except Exception:
            response = JSONResponse({"detail": "调用失败，请检查模型、工具或存储服务"}, status_code=503)
        if request.url.path.startswith("/v1/"):
            try:
                access.audit(request, request_id, response.status_code, round((perf_counter()-started)*1000))
            except sqlite3.Error:
                # A committed write must not appear to have failed and be submitted twice.
                app.state.audit_failures += 1
                response.headers["X-Audit-Status"] = "unavailable"
        response.headers["X-Queue-Ms"] = str(getattr(request.state,"queue_ms",0))
        elapsed = round((perf_counter()-started)*1000)
        response.headers["X-Request-ID"] = response.headers["X-Trace-ID"] = request_id
        response.headers["X-Elapsed-Ms"] = str(elapsed)
        metrics.record(request, response, request_id, elapsed)
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.exception_handler(RequestValidationError)
    async def invalid(request, exc):
        return JSONResponse({"detail": [{"field": e["loc"], "type": e["type"]} for e in exc.errors()]},
                            status_code=422)

    @app.get("/", include_in_schema=False)
    async def home():
        return RedirectResponse("/login")

    @app.get("/login", include_in_schema=False)
    @app.get("/admin", include_in_schema=False)
    @app.get("/knowledge", include_in_schema=False)
    @app.get("/chat", include_in_schema=False)
    @app.get("/work", include_in_schema=False)
    async def chat_page(request: Request):
        route = request.url.path
        if route != "/login":
            try:
                user = access.authenticate(request)
            except HTTPException:
                return RedirectResponse("/login?next=" + route)
            if route == "/admin" and user != ADMIN:
                return RedirectResponse("/chat")
        nonce = secrets.token_hex(16)
        filename = f"rag_{route[1:]}.html"
        page = Path(__file__).with_name(filename).read_text(encoding="utf-8")
        if route != "/login":
            shared = Path(__file__).with_name("rag_session.js").read_text(encoding="utf-8")
            page = page.replace("/* session */", shared)
        return HTMLResponse(page.replace("__NONCE__", nonce), headers={
            "Content-Security-Policy": (
                f"default-src 'none'; script-src 'nonce-{nonce}'; style-src 'nonce-{nonce}'; "
                "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'"
            )
        })

    app.state.audit_failures = 0
    app.state.prewarmed = False

    @app.get("/health")
    async def health():
        return {"status":"running", "busy":bool(capacity.active), "offline":offline,
                "active":capacity.active,"waiting":capacity.waiting,"rejected":capacity.rejected,
                "audit_failures":app.state.audit_failures,"prewarmed":app.state.prewarmed}

    api = APIRouter(prefix="/v1", dependencies=[Depends(auth)])
    tasks = APIRouter(dependencies=[Depends(admitted)])

    @api.get("/admin/metrics", dependencies=[Depends(require_admin)])
    async def performance(trace_id: str = ""):
        result = metrics.report(trace_id)
        if result is None:
            raise HTTPException(404, "该记录不在近期窗口内")
        return result

    @api.get("/models")
    async def models(request: Request):
        return {"user": asdict(request.state.user), "provider": preset.provider, "model": preset.model, "strategy": settings.strategy,
                "offline": offline, "embedding": config.tools.file.knowledge_embedding,
                "reranker": config.tools.file.knowledge_reranker,
                "memory_guard": config.tools.file.knowledge_memory_guard, "available_gib": available_gib()}

    @tasks.get("/tools")
    async def discover(request: Request):
        session = await tools_for(request)
        ctx, settings = request.state.ctx, request.state.settings
        async with (session.acquire() if session else business_tools(ctx, settings)) as tools:
            return {"transport": settings.tool_transport, "tools": tools.get_definitions()}

    async def execute(request, name, args):
        ctx, settings = request.state.ctx, request.state.settings
        request.state.tools = [name]
        if name not in settings.allowed_tools:
            raise HTTPException(403, "该工具未启用")
        session = await tools_for(request)
        scoped = settings.model_copy(update={"allowed_tools": [name]})
        async with (session.acquire() if session else business_tools(ctx, scoped)) as tools:
            if not tools.has(name):
                raise HTTPException(403, "该工具未启用")
            trace = RunTrace()
            request.state.steps = trace.steps
            span = trace.start("tool", name=name)
            result = await tools.execute(name, args)
            if getattr(result, "is_error", False):
                raise HTTPException(502, "工具调用失败")
            data = json.loads(result)
            trace.tool_done(span, data)
            return data

    @tasks.post("/knowledge/search")
    async def search(request: Request, body: Search):
        return await execute(request, "knowledge_search", body.model_dump())

    @tasks.post("/tools/department_lookup")
    async def directory(request: Request, body: Department):
        return await execute(request, "department_lookup", body.model_dump())

    @tasks.post("/agent/chat")
    async def chat(request: Request, body: Chat):
        settings = request.state.settings
        if body.policy_only:
            if "knowledge_search" not in settings.allowed_tools:
                raise HTTPException(403, "知识检索未启用")
            if len(body.question) > 256 or body.session or body.profile:
                raise HTTPException(422, "制度核验限 256 字，不支持会话和记忆")
            request.state.target = "policy_only"
            settings = request.state.settings = settings.model_copy(
                update={"allowed_tools": ["knowledge_search"], "strategy": "guided"})
        local = preset.provider == "ollama"
        if not local and (body.profile or body.session):
            raise HTTPException(403, "云端模型不允许使用本地会话和记忆")
        guard = local and config.tools.file.knowledge_memory_guard
        if guard and not offline and getattr(request.state, "queued", False) and not room_for_model():
            from nanobot.agent.tools._local_memory import wait_for_release
            await wait_for_release()
        if offline or (guard and not room_for_model()):
            reason = request.state.fallback = "offline" if offline else "low_memory"
            data = await execute(request, "knowledge_search", {"query": body.question[:256], "limit": 3})
            return {"mode": "retrieval_only", "answer": None, "tools": ["knowledge_search"],
                    "trace": [{"stage": "input"}, {"stage": reason}, *request.state.steps, {"stage": "evidence"}],
                    "reason": reason, "retrieval": data}
        memory = (memory_for(request, body.profile or "default", body.session)
                  if body.profile or body.session else None)
        provider = LocalProvider(RagChat(config, settings), guard=guard, policy_only=body.policy_only)
        request.state.steps = provider.trace.steps
        if local and single_model and (body.policy_only or settings.adaptive_reuse):
            provider.backend.burst_keep_alive = lambda: reuse_window(
                available_gib(), capacity.model_waiting, settings.adaptive_reuse)
        if local and body.policy_only:
            provider.review_cache = reviews
            provider.review_scope = (request.state.ctx.workspace, preset.model, request.state.user.role)
        result = await run(body.question, config, provider, memory, ctx=request.state.ctx,
                           tool_session=await tools_for(request))
        request.state.tools = [name for name in result.tools_used if name in settings.allowed_tools]
        if result.error:
            raise HTTPException(502, "模型或 Agent 执行失败")
        return {"mode": "agent", "answer": result.final_content, "tools": result.tools_used,
                "trace": [{"stage": "input"}, *provider.trace.steps, {"stage": "output"}],
                "stop_reason": result.stop_reason, "context": provider.context_stats}

    profiles = APIRouter(prefix="/profiles/{profile}")

    @profiles.get("/memories")
    async def notes(request: Request, profile: Name):
        return memory_for(request, profile).notes()

    @profiles.put("/memories/{key}")
    async def remember(request: Request, profile: Name, key: Name, body: Note):
        try:
            memory_for(request, profile).update(key, body.value)
        except ValueError as exc:
            raise HTTPException(409, "记忆容量已满或格式无效") from exc
        return {"saved": True}

    @profiles.delete("/memories/{key}")
    async def forget(request: Request, profile: Name, key: Name):
        if not memory_for(request, profile).update(key, None):
            raise HTTPException(404, "记忆不存在")
        return {"deleted": True}

    @profiles.post("/recall")
    async def recall(request: Request, profile: Name, body: Search):
        ctx, settings = request.state.ctx, request.state.settings
        embed = None
        if (config.tools.file.knowledge_embedding and "knowledge_search" in settings.allowed_tools
                and KnowledgeSearchTool.enabled(ctx)):
            embed = KnowledgeSearchTool.create(ctx)._embed
        notes, mode = await memory_for(request, profile).recall(body.query, settings, embed)
        return {"mode": mode, "notes": notes[:body.limit]}

    @profiles.get("/sessions/{session}")
    async def history(request: Request, profile: Name, session: Name):
        return {"messages": memory_for(request, profile, session).history()}

    @profiles.delete("/sessions/{session}")
    async def clear(request: Request, profile: Name, session: Name):
        if not memory_for(request, profile, session).clear_session():
            raise HTTPException(404, "会话不存在")
        return {"deleted": True}

    tasks.include_router(profiles)
    tasks.include_router(knowledge_router(config.tools.file, access))
    tasks.include_router(admin_router(access))
    tasks.include_router(work_router(access))
    api.include_router(tasks)
    app.include_router(account_router(access))
    app.include_router(api)
    return app


def local_app():
    load_dotenv(ROOT / ".env.rag", interpolate=False)
    config = load_config()
    if directory := os.getenv("NANOBOT_RAG_DATA"):
        data = Path(directory).expanduser()
        if not data.is_absolute():
            raise ValueError("NANOBOT_RAG_DATA 必须是绝对路径")
        config.agents.defaults.workspace = str(data / "workspace")
    return create_app(config, AgentSettings.load(ROOT), offline=os.getenv("NANOBOT_RAG_OFFLINE") == "1")


if __name__ == "__main__":
    import argparse
    import getpass
    import sys

    import uvicorn

    parser = argparse.ArgumentParser()
    parser.add_argument("--set-admin", action="store_true", help="本机设置或重置 admin 密码后退出")
    parser.add_argument("--init-admin", action="store_true", help="仅在尚未初始化时设置 admin，随后退出")
    args = parser.parse_args()
    application = local_app()
    store = application.state.access
    if args.set_admin or not store.has_admin():
        if not sys.stdin.isatty():
            raise SystemExit("请在本机终端执行 python -m nanobot.rag_api --set-admin")
        print("请设置后台账号 admin 的密码，长度 10 至 128 个字符。输入时不会显示。")
        while True:
            password = getpass.getpass("新密码：")
            if not password.strip() or not 10 <= len(password) <= 128:
                print("密码长度不符合要求。")
                continue
            if password == getpass.getpass("再次输入："):
                store.set_admin(password)
                del password
                break
            print("两次输入不一致。")
        print("管理员密码已保存。")
    if not (args.set_admin or args.init_admin):
        uvicorn.run(application, host="127.0.0.1", port=8765, access_log=False)
