"""Two read-only business tools shared by the direct and stdio MCP transports."""
import argparse
import asyncio
import json
import os
import sys
from contextlib import AsyncExitStack, asynccontextmanager
from pathlib import Path

from nanobot.agent.tools.base import Tool, tool_parameters
from nanobot.agent.tools.context import ToolContext
from nanobot.agent.tools.knowledge import KnowledgeSearchTool
from nanobot.agent.tools.registry import ToolRegistry
from nanobot.agent.tools.schema import StringSchema, tool_parameters_schema
from nanobot.config.schema import MCPServerConfig, ToolsConfig


@tool_parameters(tool_parameters_schema(
    department=StringSchema("部门全称，如财务部", min_length=1, max_length=40),
    required=["department"],
))
class DirectoryTool(Tool):
    name = "department_lookup"
    description = "根据已知的部门全称，查询模拟公司通讯录中的内部分机号码。"
    read_only = True

    async def execute(self, department, **kwargs):
        extensions = {"信息技术部": "8106", "财务部": "8203", "人力资源部": "8301"}
        return json.dumps({"department": department, "extension": extensions.get(department.strip())},
                          ensure_ascii=False)


def local_tools(ctx, allowed):
    registry = ToolRegistry()
    if "knowledge_search" in allowed and KnowledgeSearchTool.enabled(ctx):
        registry.register(KnowledgeSearchTool.create(ctx))
    if "department_lookup" in allowed:
        registry.register(DirectoryTool())
    return registry


class BusinessTool(Tool):
    """Expose stable names to existing prompts while retaining the native MCP wrapper."""
    read_only = True

    def __init__(self, wrapped):
        self.wrapped = wrapped
        self.failed = False

    @property
    def name(self):
        return self.wrapped.name.removeprefix("mcp_business_")

    @property
    def description(self):
        return self.wrapped.description

    @property
    def parameters(self):
        return self.wrapped.parameters

    def validate_params(self, params):
        return self.wrapped.validate_params(params)

    async def execute(self, **kwargs):
        result = await self.wrapped.execute(**kwargs)
        self.failed |= bool(getattr(result, "is_error", False))
        return result

    async def ping(self):
        await self.wrapped._session.send_ping()


@asynccontextmanager
async def business_tools(ctx, settings):
    allowed = set(settings.allowed_tools)
    if not KnowledgeSearchTool.enabled(ctx):
        allowed.discard("knowledge_search")
    if settings.tool_transport == "direct" or not allowed:
        yield local_tools(ctx, allowed)
        return

    from nanobot.agent.tools.mcp import connect_mcp_servers

    env = {"PYTHONUTF8": "1", "RAG_FILE_CONFIG": ctx.config.file.model_dump_json()}
    if os.getenv("NANOBOT_RAG_HOST_GUARD") == "1":
        env["NANOBOT_RAG_HOST_GUARD"] = "1"
    if "knowledge_search" in allowed and os.getenv("NANOBOT_RAG_PASSWORD"):
        env["NANOBOT_RAG_PASSWORD"] = os.environ["NANOBOT_RAG_PASSWORD"]
    server = MCPServerConfig(
        type="stdio", command=sys.executable, cwd=str(Path(__file__).resolve().parents[1]),
        args=["-m", "nanobot.rag_tools", "--workspace", str(Path(ctx.workspace).resolve()),
              "--allow", *sorted(allowed)],
        enabled_tools=sorted(allowed), env=env, tool_timeout=settings.tool_timeout,
    )
    remote = ToolRegistry()
    try:
        connections = await asyncio.wait_for(connect_mcp_servers({"business": server}, remote), 25)
    except TimeoutError as exc:
        raise RuntimeError("MCP 服务启动超时。") from exc
    try:
        registry = ToolRegistry()
        for name in remote.tool_names:
            alias = BusinessTool(remote.get(name))
            if alias.name in allowed:
                registry.register(alias)
        if "business" not in connections or set(registry.tool_names) != allowed:
            raise RuntimeError("MCP 服务或工具发现失败，请检查环境和服务日志。")
        yield registry
    finally:
        for connection in connections.values():
            await connection.aclose()


class ToolSession:
    """One lazy stdio registry per app or evaluation run, never shared across workspaces."""

    def __init__(self, ctx, settings, idle_seconds=90):
        if settings.tool_transport != "stdio":
            raise ValueError("只有 stdio 工具需要复用连接")
        self.ctx = ctx
        self.settings = settings
        self.idle_seconds = idle_seconds
        self._stack = AsyncExitStack()
        self._lock = asyncio.Lock()
        self._registry = None
        self._timer = None
        self._closed = False
        self.opens = 0
        self.reuses = 0

    async def _reset(self):
        self._registry = None
        await self._stack.aclose()

    async def _expire(self):
        await asyncio.sleep(self.idle_seconds)
        async with self._lock:
            self._timer = None
            await self._reset()

    def _cancel_timer(self):
        if self._timer:
            self._timer.cancel()
            self._timer = None

    async def aclose(self):
        async with self._lock:
            self._closed = True
            self._cancel_timer()
            await self._reset()

    @asynccontextmanager
    async def acquire(self):
        async with self._lock:
            if self._closed:
                raise RuntimeError("会话已关闭")
            self._cancel_timer()
            try:
                if self._registry is not None and self._registry.tool_names:
                    tool = self._registry.get(self._registry.tool_names[0])
                    try:
                        await asyncio.wait_for(tool.ping(), timeout=2)
                    except Exception:
                        await self._reset()
                if self._registry is None:
                    self._registry = await self._stack.enter_async_context(business_tools(self.ctx, self.settings))
                    self.opens += 1
                else:
                    self.reuses += 1
                yield self._registry
                if any(self._registry.get(n).failed for n in self._registry.tool_names):
                    await self._reset()
                elif self.idle_seconds:
                    self._timer = asyncio.create_task(self._expire())
            except BaseException:
                await self._reset()
                raise


async def serve(registry):
    from mcp import types
    from mcp.server import Server
    from mcp.server.stdio import stdio_server

    server = Server("nanobot-business")

    @server.list_tools()
    async def discover():
        return [types.Tool(
            name=tool.name, description=tool.description,
            inputSchema={**tool.parameters, "additionalProperties": False},
            annotations=types.ToolAnnotations(readOnlyHint=True, destructiveHint=False),
        ) for tool in (registry.get(name) for name in registry.tool_names)]

    @server.call_tool()
    async def dispatch(name, arguments):
        result = await registry.execute(name, arguments)
        return types.CallToolResult(
            content=[types.TextContent(type="text", text=str(result))],
            isError=bool(getattr(result, "is_error", False)),
        )

    async with stdio_server() as (reader, writer):
        await server.run(reader, writer, server.create_initialization_options())


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--workspace", required=True, type=Path)
    parser.add_argument("--allow", nargs="+", choices=["knowledge_search", "department_lookup"],
                        default=["knowledge_search", "department_lookup"])
    args = parser.parse_args()
    config = ToolsConfig.model_validate({
        "restrictToWorkspace": True,
        "file": json.loads(os.getenv("RAG_FILE_CONFIG", '{"knowledgeSearch":true}')),
    })
    context = ToolContext(config=config, workspace=str(args.workspace.resolve()))
    asyncio.run(serve(local_tools(context, args.allow)))
