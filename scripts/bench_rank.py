"""Compare token counting with and without caching on identical synthetic documents."""
from statistics import median
from time import perf_counter
from unittest.mock import patch

from nanobot.agent.tools import knowledge as k


def run():
    topics = ["门禁卡","报销","出差","请假","办公用品","入职","电脑","补贴"]
    chunks = [{"text":f"第{i}条 " + (topics[i%8]+"办理流程和适用范围，请在规定时间内提交材料。")*8,
               "line":i+1,"source":"sample.md"} for i in range(400)]
    queries = [list(k._tokens(t+"办理")) for t in topics]*5
    baseline, cached = [], []
    k._frequencies.cache_clear()
    for terms in queries:
        with patch.object(k, "_frequencies", k._frequencies.__wrapped__):
            t = perf_counter()
            expected = k._rank(chunks,terms,3)
            baseline.append(perf_counter()-t)
        t = perf_counter()
        actual = k._rank(chunks,terms,3)
        cached.append(perf_counter()-t)
        assert actual == expected
    print("400 chunks, 40 queries, identical Top3. Median ms, baseline/cached/speedup",
          median(baseline)*1000, median(cached)*1000, median(baseline)/median(cached))


if __name__ == "__main__":
    run()
