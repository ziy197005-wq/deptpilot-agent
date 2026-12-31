"""Native model adapters for the project RAG entry points, independent of tool policy."""
import json
import os
from pathlib import Path
from typing import Literal
from uuid import uuid4

import httpx
from pydantic import Field

from nanobot.config_base import Base
from nanobot.providers.base import LLMResponse, ToolCallRequest


class AgentSettings(Base):
    tool_transport: Literal["stdio", "direct"] = "direct"
    allowed_tools: list[Literal["knowledge_search", "department_lookup"]] = Field(
        default_factory=lambda: ["knowledge_search", "department_lookup"])
    tool_timeout: int = Field(90, ge=1, le=300)
    strategy: Literal["guided", "native"] = "guided"
    max_iterations: int = Field(4, ge=1, le=32)
    max_query_rewrites: int = Field(1, ge=0, le=5)
    parallel_tools: bool = False
    integer_shortcut: bool = True
    unload_after_request: bool = True
    prewarm: bool = False
    adaptive_reuse: bool = True
    history_tokens: int = Field(768, ge=0, le=8192)
    memory_top_k: int = Field(2, ge=0, le=5)
    memory_similarity: float = Field(0.55, ge=0, le=1)

    @classmethod
    def load(cls, root: Path):
        return cls.model_validate_json((root / "configs/agent-runtime.json").read_bytes())


def reuse_window(free, waiting, adaptive=True):
    """Only for guarded, single-model policy reviews. Never retain under pressure."""
    if not free or free < 4.5:
        return 0
    if waiting:
        return "10s"
    if adaptive:
        return "6s" if free >= 5.5 else "2s"
    return 0


def arguments(value):
    args = json.loads(value) if isinstance(value, str) else value
    if not isinstance(args, dict):
        raise ValueError("模型返回的工具参数无法解析。")
    return args


def ollama_messages(messages):
    # AgentRunner stores OpenAI-style JSON strings. Ollama expects argument objects.
    names = {}
    for msg in messages:
        row = {"role": msg["role"], "content": msg.get("content") or ""}
        if msg.get("tool_calls"):
            row["tool_calls"] = []
            for call in msg["tool_calls"]:
                fn = call["function"]
                names[call["id"]] = fn["name"]
                row["tool_calls"].append({"function": {"name": fn["name"], "arguments": arguments(fn["arguments"])}})
        if msg["role"] == "tool":
            row["tool_name"] = names.get(msg.get("tool_call_id"), msg.get("name", ""))
        yield row


class RagChat:
    def __init__(self, config, settings, *, transport=None):
        self.preset = p = config.model_presets[config.agents.defaults.model_preset]
        self.local = p.provider == "ollama"
        self.settings = settings
        self.transport = transport
        self.burst_keep_alive = None
        if self.local:
            base = config.providers.ollama.api_base or "http://127.0.0.1:11434"
            self.url = base.rstrip("/").removesuffix("/v1") + "/api/chat"
        elif p.provider in {"openai", "custom"}:
            self.base = getattr(config.providers, p.provider).api_base
            self.key = os.getenv("NANOBOT_RAG_API_KEY")
            if not self.base or not self.key:
                raise ValueError("Set providers.<provider>.apiBase and NANOBOT_RAG_API_KEY")
        else:
            raise ValueError(f"Unsupported RAG provider: {p.provider}")

    async def prewarm(self):
        """Optional single-model startup. No employee content is sent."""
        if not self.local:
            return False
        try:
            async with httpx.AsyncClient(transport=self.transport, trust_env=False, timeout=20) as client:
                r = await client.post(self.url, json={"model":self.preset.model,"messages":[],
                    "stream":False,"keep_alive":"30s","options":{"num_ctx":self.preset.context_window_tokens}})
                return r.is_success
        except httpx.HTTPError:
            return False

    async def invoke(self, messages, *, tools=None, schema=None):
        reply = await (self._ollama if self.local else self._compatible)(messages, tools, schema)
        if reply.finish_reason == "length":
            raise RuntimeError("模型输出被截断，请检查生成长度及推理设置。")
        if reply.finish_reason == "error" or not (reply.content or reply.tool_calls):
            raise RuntimeError("模型没有返回可用回答或工具调用。")
        return reply

    async def _ollama(self, messages, tools, schema):
        p = self.preset
        body = dict(model=p.model, messages=list(ollama_messages(messages)), stream=False,
                    keep_alive=0 if self.settings.unload_after_request else "5m",
                    options=dict(num_ctx=p.context_window_tokens, num_predict=p.max_tokens, temperature=p.temperature))
        if p.reasoning_effort is not None:
            body["think"] = p.reasoning_effort != "none"
        if tools:
            body["tools"] = tools
        if schema:
            body["format"] = schema
        if self.settings.unload_after_request and self.burst_keep_alive:
            body["keep_alive"] = self.burst_keep_alive()
        async with httpx.AsyncClient(transport=self.transport, trust_env=False, timeout=120) as client:
            response = await client.post(self.url, json=body)
            response.raise_for_status()
            data = response.json()
        msg = data["message"]
        calls = [ToolCallRequest(c.get("id") or uuid4().hex, c["function"]["name"],
                                 arguments(c["function"]["arguments"])) for c in msg.get("tool_calls") or []]
        reason = data.get("done_reason", "stop")
        return LLMResponse(msg.get("content"), calls, "tool_calls" if calls and reason != "length" else reason)

    async def _compatible(self, messages, tools, schema):
        from nanobot.providers.openai_compat_provider import OpenAICompatProvider

        p = self.preset
        extra = {"response_format": {"type": "json_schema", "json_schema": {
            "name": "answer", "schema": {**schema, "additionalProperties": False}, "strict": True,
        }}} if schema else {}
        provider = OpenAICompatProvider(api_key=self.key, api_base=self.base, default_model=p.model,
                                        provider_name=p.provider, extra_body=extra)
        try:
            return await provider.chat(messages, tools=tools, model=p.model,
                                       max_tokens=p.max_tokens, temperature=p.temperature)
        finally:
            await provider.aclose()
