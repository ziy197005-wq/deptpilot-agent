"""Fixed-size, process-local telemetry. Never store inputs, URLs or tool payloads."""
from collections import deque
from math import ceil


def percentiles(values):
    values = sorted(values)
    return {f"p{p}_ms": values[ceil(len(values)*p/100)-1] if values else None
            for p in (50, 95, 99)}


def stages(steps):
    totals = {}
    for step in steps:
        stage = step["stage"]
        if stage in ("review", "rewrite", "model"):
            stage = "model"
        elif stage != "tool":
            continue
        if "ms" in step:
            totals[stage] = totals.get(stage, 0) + step["ms"]
        for key in ("embedding", "retrieval"):
            if key+"_ms" in step:
                totals[key] = totals.get(key, 0) + step[key+"_ms"]
    return totals


class Metrics:
    def __init__(self, limit=512):
        self.rows = deque(maxlen=limit)

    def record(self, request, response, trace_id, elapsed):
        state = request.state
        durations = stages(getattr(state, "steps", ()))
        durations.update(total=elapsed, queue=getattr(state, "queue_ms", 0))
        response.headers["Server-Timing"] = ", ".join(f"{k};dur={v}" for k,v in durations.items())
        endpoint = getattr(request.scope.get("endpoint"), "__name__", "")
        if endpoint in ("chat", "search", "keywords", "directory") and hasattr(state, "user"):
            self.rows.append(dict(trace_id=trace_id, route=endpoint, status=response.status_code,
                                  fallback=getattr(state, 'fallback', None), **durations))

    def report(self, trace_id):
        rows = list(self.rows)
        if trace_id:
            return next((row for row in rows if row["trace_id"] == trace_id), None)
        report = {}
        for route in sorted({r["route"] for r in rows}):
            group = [r for r in rows if r["route"] == route]
            ok = [r for r in group if r["status"] == 200]
            stats = {}
            for key in ("total", "queue", "model", "tool", "retrieval", "embedding"):
                samples = [r[key] for r in ok if key in r]
                if samples:
                    stats[key] = dict(n=len(samples), **percentiles(samples))
            report[route] = dict(requests=len(group), ok=len(ok),
                                 retrieval_only=sum(bool(r["fallback"]) for r in ok),
                                 rejected=sum(r["status"] == 429 for r in group), timings=stats)
        return dict(window=self.rows.maxlen, routes=report)
