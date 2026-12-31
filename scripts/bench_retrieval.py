"""Offline full tool benchmark. Run unchanged against both source trees."""
import asyncio
import hashlib
import json
import os
import statistics
import tempfile
from pathlib import Path
from time import perf_counter

from nanobot.agent.tools.knowledge import KnowledgeSearchTool, _frequencies
from nanobot.rag_config import load_config, tool_context


async def measure(size):
    with tempfile.TemporaryDirectory() as folder:
        config = load_config()
        config.agents.defaults.workspace = folder
        config.tools.file.knowledge_embedding = config.tools.file.knowledge_reranker = ""
        docs = Path(folder) / "knowledge"
        docs.mkdir()
        topics = ["入职","报销","年假","门禁卡","缴费","出差","电脑","补贴"]
        lines = [f"编号A{i} {topics[i%8]}办理流程，申请人应按规定时间提交材料。" * 4
                 for i in range(size)]
        for n in range(0,size,300):
            (docs/f"policy-{n}.md").write_text("\n".join(lines[n:n+300]), encoding="utf8")
        tool = KnowledgeSearchTool.create(tool_context(config))
        assert len(tool._read_chunks()[1]) == size
        _frequencies.cache_clear()
        digest = hashlib.sha256()
        times = []
        for i in range(31):
            started = perf_counter()
            number = (i*37) % size
            result = await tool.execute(f"编号A{number} {topics[number%8]}办理流程")
            times.append(round((perf_counter()-started)*1000, 3))
            assert json.loads(result)["hits"]
            digest.update(result.encode())
        warm = times[1:]
        return dict(chunks=size, first_ms=times[0], median_ms=statistics.median(warm),
                    p95_ms=sorted(warm)[28], sha256=digest.hexdigest(), samples_ms=times)


async def main():
    os.environ.pop("NANOBOT_RAG_PASSWORD", None)
    for size in (400,800,1200):
        print(json.dumps(await measure(size)),flush=True)


if __name__ == "__main__":
    asyncio.run(main())
