"""Offline AgentRunner regression suite or sequential local Ollama comparison."""
import argparse
import asyncio
import json
import os
import re
from contextlib import aclosing, nullcontext
from datetime import datetime, timezone
from statistics import median
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter
from types import SimpleNamespace

from nanobot.agent.rag_memory import LocalMemory
from nanobot.rag_metrics import percentiles, stages
from nanobot.agent.rag_runtime import ROOT, LocalProvider, RunTrace, run
from nanobot.agent.tools._local_memory import available_gib, room_for_model, wait_for_release
from nanobot.rag_config import load_config, tool_context
from nanobot.config.schema import Config as Config
from nanobot.providers.base import LLMResponse, ToolCallRequest
from nanobot.providers.rag_chat import AgentSettings, RagChat, reuse_window
from nanobot.rag_tools import ToolSession

from scripts.eval_bank import BANK, DATA as DATA, read_bank, source


class EvaluationTrace(RunTrace):
    """Collect only source locations from actual tool returns, never the expected answer."""

    def tool_done(self, span, data, failed=False):
        super().tool_done(span, data, failed)
        if not failed and span[0]["name"] == "knowledge_search" and isinstance(data, dict):
            span[0]["lines"] = [
                h["line"] for h in data.get("hits", [])[:3] if h["source"] == "knowledge/policy.md"
            ]


class EvaluationProvider(LocalProvider):
    async def chat(self, *args, **kwargs):
        reply = await super().chat(*args, **kwargs)
        # Ollama can acknowledge keep_alive=0 before memory is reclaimed.
        if self.guard and self.settings.unload_after_request:
            await wait_for_release(room_for_model)
        return reply


class Replay:
    """Scripted tool requests for wiring checks. No model or gold labels are loaded."""

    local = True
    preset = SimpleNamespace(provider="ollama", model="replay")

    def __init__(self, settings):
        self.settings = settings

    async def invoke(self, messages, *, schema=None, tools=None):
        question = messages[-1]["content"]
        if schema:
            department = "信息技术部" if "分机" in question else ""
            return LLMResponse(content=json.dumps(dict(source=1, department=department)))
        if not tools:
            return LLMResponse(content="寄养补贴")
        if "财务部" in question:
            call = dict(name="department_lookup", args={"department": "财务部"})
        else:
            call = dict(name="knowledge_search", args={"query": question})
        return LLMResponse("", [ToolCallRequest("replay", call["name"], call["args"])], "tool_calls")


def score(case, steps, answer, status, ms):
    tools = [s["name"] for s in steps if s["stage"] == "tool"]
    searches = [s for s in steps if s["stage"] == "tool" and s["name"] == "knowledge_search"]
    # A rewrite can repeat a search without changing the intended tool route.
    route = [name for i, name in enumerate(tools)
             if not (i and name == tools[i-1] == "knowledge_search")]
    hit = None
    if "line" in case:
        hit = any(case["line"] in s.get("lines", []) for s in searches)
    matched = status == "completed" and bool(re.search(case["answer"], answer.strip(), re.S))
    tools_ok = route == case["tools"] and (bool(route) or status == "completed")
    citations = re.findall(r"\[([^\[\]]+:[0-9]+)\]", answer)
    citation_ok = None
    if "line" in case:
        citation_ok = (status == "completed" and hit and bool(citations)
                       and set(citations) == {f"knowledge/policy.md:{case['line']}"})
    refusal_ok = matched and not citations if case.get("refusal") else None
    return dict(timings=stages(steps), citation_ok=citation_ok, refusal_ok=refusal_ok, id=case["id"], status=status, tools=tools, tools_ok=tools_ok, hit3=hit,
                modes=[s.get("mode") for s in searches], answer=answer, answer_ok=matched,
                passed=status == "completed" and tools_ok and matched and hit is not False,
                ms=ms, stages=[s["stage"] for s in steps])


def summarize(rows):
    times = sorted(row["ms"] for row in rows if row["status"] == "completed")
    summary = {"total": len(rows), "completed": len(times)}
    for key in ("tools_ok", "hit3", "answer_ok", "citation_ok", "refusal_ok", "passed"):
        values = [row[key] for row in rows if row[key] is not None]
        summary[key] = {"correct": sum(values), "count": len(values),
                        "rate": round(sum(values) / len(values), 4) if values else None}
    summary["median_ms"] = median(times) if times else None
    summary.update(percentiles(times))
    return summary


async def evaluate(config, settings, cases, model, *, reuse=True):
    session = None
    if reuse and settings.tool_transport == "stdio":
        ctx = tool_context(config)
        session = ToolSession(ctx, settings, idle_seconds=0)
    start = perf_counter()
    async with (aclosing(session) if session else nullcontext()):
        result = await _evaluate(config, settings, cases, model, session)
    stats = result["summary"]
    stats["total_ms"] = round((perf_counter() - start) * 1000)
    stats["first_ms"] = result["rows"][0]["ms"]
    later = [row["ms"] for row in result["rows"][1:] if row["status"] == "completed"]
    stats["later_median_ms"] = median(later) if later else None
    if session:
        stats.update(opens=session.opens, reuses=session.reuses)
    return result


async def _evaluate(config, settings, cases, model, session):
    preset = config.model_presets[config.agents.defaults.model_preset]
    if model:
        preset.model = model
    rows = []
    for case in cases:
        if model and not room_for_model():
            raise SystemExit("可用内存不足，已停止评测，未覆盖已有报告。")
        chat = RagChat(config, settings) if model else Replay(settings)
        file = config.tools.file
        if (model and settings.adaptive_reuse and file.knowledge_memory_guard
                and not file.knowledge_embedding and not file.knowledge_reranker):
            chat.burst_keep_alive = lambda: reuse_window(available_gib(), False)
        provider = EvaluationProvider(chat, guard=bool(model))
        provider.trace = EvaluationTrace()
        start = perf_counter()
        try:
            async with asyncio.timeout(180):
                memory = None
                if "history" in case:
                    memory = LocalMemory(Path(config.agents.defaults.workspace), "eval", case["id"])
                    memory.record(*case["history"])
                result = await run(case["question"], config, provider, memory, tool_session=session)
            answer = result.final_content or ""
            status = "error" if result.error else result.stop_reason
        except Exception as exc:
            status, answer = type(exc).__name__, ""
        steps = provider.trace.steps
        if any(s["stage"] == "low_memory" for s in steps):
            raise SystemExit("运行中触发内存保护，已停止评测。")
        if status == "completed" and any(s.get("failed") for s in steps):
            status = "step_error"
        row = score(case, steps, answer, status, round((perf_counter() - start) * 1000))
        if "history" in case:
            row["context_tokens"] = (provider.context_stats or {}).get("used", 0)
            row["passed"] &= row["context_tokens"] > 0
        rows.append(row)
        print(model or "replay", case["id"], status, "PASS" if row["passed"] else "FAIL", flush=True)
    return {"model": model or "scripted", "summary": summarize(rows), "rows": rows}


async def main():
    parser = argparse.ArgumentParser(description="默认离线回放。重复指定 --model 可串行比较本机 Ollama 模型。")
    parser.add_argument("--model", action="append", help="已安装的 Ollama 模型名")
    parser.add_argument("--hybrid", action="store_true", help="使用配置中的向量模型，默认仅 BM25")
    parser.add_argument("--transport", choices=["direct", "stdio"], default="direct")
    parser.add_argument("--per-request", action="store_true", help="stdio 对照组，每道题独立启动 MCP")
    suite = parser.add_mutually_exclusive_group()
    suite.add_argument("--bank", nargs="?", type=Path, const=BANK, help="从独立 SQLite 题库读取题目和制度")
    suite.add_argument("--extended", action="store_true", help="扩展题库，使用独立临时工作区")
    args = parser.parse_args()
    if (args.extended or args.bank) and not args.model:
        parser.error("扩展题库需要本地模型")
    if args.per_request and args.transport != "stdio":
        parser.error("--per-request 仅用于 stdio")
    if args.hybrid and not args.model:
        parser.error("--hybrid 仅用于真实模型评测")
    if args.model and (any(not m.strip() for m in args.model) or len(set(args.model)) != len(args.model)):
        parser.error("请指定非空且不重复的模型名")
    config = load_config()
    preset = config.model_presets[config.agents.defaults.model_preset]
    if args.model and preset.provider != "ollama":
        parser.error("仅支持本机 Ollama，请先检查模型配置")
    config.providers.ollama.api_base = "http://127.0.0.1:11434/v1"
    file = config.tools.file
    file.knowledge_memory_guard = True
    file.knowledge_reranker = ""
    if not args.hybrid:
        file.knowledge_embedding = ""
    elif not file.knowledge_embedding:
        parser.error("未配置向量模型")
    # Avoid touching the user's persistent index from this standalone process.
    os.environ.pop("NANOBOT_RAG_PASSWORD", None)
    settings = AgentSettings.load(ROOT) if args.model else AgentSettings()
    if args.model:
        settings.integer_shortcut = False
    settings.tool_transport = args.transport
    settings.unload_after_request = True
    cases, lines = read_bank(args.bank) if args.bank else source(args.extended)
    reuse = args.transport == "stdio" and not args.per_request
    runs = []
    for model in args.model or [None]:
        with TemporaryDirectory() as root:
            workspace = Path(root) / "workspace"
            folder = workspace / "knowledge"
            folder.mkdir(parents=True)
            (folder / "policy.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
            config.agents.defaults.workspace = str(workspace)
            runs.append(await evaluate(config, settings, cases, model, reuse=reuse))
    mode = "ollama" if args.model else "replay"
    report = dict(mode=mode, suite="sqlite" if args.bank else "extended" if args.extended else "base",
                  settings=settings.model_dump(), embedding=file.knowledge_embedding,
                  reuse=reuse, chunk_strategy=file.knowledge_chunk_strategy,
                  parent_chars=file.knowledge_parent_chars, query_expansion=file.knowledge_query_expansion,
                  min_similarity=file.knowledge_min_similarity,
                  cases=cases, runs=runs)
    folder = ROOT / ".rag-state/evaluations"
    folder.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    path = folder / f"{mode}-{stamp}.json"
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print("model | tool route | hit@3 | answer rule | pass | median ms | p95 ms")
    for item in runs:
        stats = item["summary"]
        ratios = [str(stats[k]["correct"]) + "/" + str(stats[k]["count"])
                  for k in ("tools_ok", "hit3", "answer_ok", "passed")]
        print(item["model"], *ratios, stats["median_ms"], stats["p95_ms"], sep=" | ")
        print("first / later median / total (ms):", stats["first_ms"], stats["later_median_ms"], stats["total_ms"])
    print(path)
    if any(r["summary"]["completed"] < len(cases) for r in runs):
        raise SystemExit(2)
    if not args.model and not all(row["passed"] for row in runs[0]["rows"]):
        raise SystemExit(1)


if __name__ == "__main__":
    asyncio.run(main())
