"""Paired retrieval benchmark using only synthetic passages and local Ollama."""
import asyncio
import json
from statistics import median
from time import perf_counter

from nanobot.agent.tools.context import ToolContext
from nanobot.agent.tools._local_memory import room_for_model
from nanobot.agent.tools.knowledge import (
    KnowledgeSearchTool, _fuse, _rank, _tokens, needs_rerank, rerank, weighted_fusion,
)
from nanobot.rag_config import ROOT, load_config

DATA = ROOT / "examples/retrieval-eval"
METHODS = ("bm25", "vector", "rrf", "weighted", "adaptive")


def metrics(ranks):
    n = len(ranks)
    return {
        "hit1": sum(r == 1 for r in ranks) / n,
        "recall3": sum(0 < r <= 3 for r in ranks) / n,
        "mrr": sum(1 / r for r in ranks if r) / n,
    }


async def main():
    config = load_config()
    model = config.model_presets[config.agents.defaults.model_preset].model
    tool = KnowledgeSearchTool.create(ToolContext(config=config.tools, workspace=str(DATA)))
    cases = json.loads((DATA / "cases.json").read_text(encoding="utf-8"))
    cases += json.loads((DATA / "extra.json").read_text(encoding="utf-8"))
    chunks = [dict(source="cases.json", line=i, text=row[0]) for i, row in enumerate(cases, 1)]
    rows = []
    if not room_for_model():
        raise SystemExit("可用内存低于 3.5 GiB，暂缓模型评测。已有报告保留。")
    await tool._semantic("预热", chunks, warm=True)
    for target, (_, paraphrase, literal) in enumerate(cases, 1):
        for kind, query in [("改写", paraphrase), ("直接", literal)]:
            start = perf_counter()
            lexical = _rank(chunks, sorted(set(_tokens(query))), 20)
            split = perf_counter()
            semantic = await tool._semantic(query, chunks, warm=target != len(cases) or kind != "直接")
            end = perf_counter()
            fused = _fuse(lexical, semantic)
            elapsed = perf_counter() - start
            weighted_start = perf_counter()
            weighted = weighted_fusion(lexical, semantic)
            weighted_ms = (end-start + perf_counter()-weighted_start)*1000
            rows.append(dict(query=query, kind=kind, expected=target, candidates=weighted,
                             conflict=needs_rerank(lexical, semantic),
                             ranks={name: [c["line"] for c in hits] for name, hits in
                                    zip(METHODS[:4], [lexical, semantic, fused, weighted])},
                             ms=dict(bm25=(split-start)*1000, vector=(end-split)*1000,
                                     rrf=elapsed*1000, weighted=weighted_ms)))
    # Group stages so that model swaps on small GPUs do not dominate the results.
    remaining = sum(r["conflict"] for r in rows)
    print("Disagreements:", remaining, flush=True)
    if remaining:
        if not room_for_model():
            raise SystemExit("评测切换模型前可用内存不足，保留原报告。")
        await rerank("预热", chunks, model, keep_alive="10s")
    for i, row in enumerate(rows, 1):
        start = perf_counter()
        ranked = row.pop("candidates")
        if row["conflict"]:
            remaining -= 1
            ranked, status = await rerank(row["query"], ranked, model, keep_alive="10s" if remaining else 0)
            if status != "ok":
                raise RuntimeError(f"Reranking failed on case {i}. No fallback scores reported.")
        row["ms"]["adaptive"] = row["ms"]["weighted"] + (perf_counter() - start)*1000
        row["ranks"]["adaptive"] = [c["line"] for c in ranked]
        if i % 8 == 0:
            print(i, "/", len(rows), flush=True)
    summary = {}
    for name in METHODS:
        positions = [r["ranks"][name] for r in rows]
        ranks = [p.index(r["expected"])+1 if r["expected"] in p else 0 for p, r in zip(positions, rows)]
        summary[name] = {**metrics(ranks), "median_ms": median(r["ms"][name] for r in rows)}
    report = dict(embedding=tool._model, reranker=model, summary=summary, rows=rows)
    (DATA / "adaptive.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    asyncio.run(main())
