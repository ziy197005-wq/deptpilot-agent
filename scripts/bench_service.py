"""Measure finite bursts through the actual ASGI API, with synthetic private data."""
import argparse
import asyncio
import json
import secrets
from time import perf_counter

import httpx

from nanobot.agent.tools._local_memory import available_gib
from scripts.policy_lab import policy_lab
from nanobot.rag_metrics import percentiles


def report(path):
    groups = {}
    with open(path, encoding="utf-8-sig") as source:
        for line in source:
            rows = json.loads(line)["rows"]
            groups.setdefault(len(rows), []).extend(rows)
    for width, rows in groups.items():
        ok = [r for r in rows if r["status"] == 200 and r["valid"]]
        print(width, len(ok), "/", len(rows), "429", sum(r["status"] == 429 for r in rows),
              percentiles([r["ms"] for r in ok]), "queue", percentiles([r["queue_ms"] for r in ok]))


async def main(model, prewarm, load=False, series=False, adaptive=True):
    if model and (available_gib() or 0) < 4:
        raise SystemExit("Memory guard")
    with policy_lab(offline=not model, prewarm=prewarm, adaptive_reuse=adaptive) as (app, _):
        password = secrets.token_urlsafe(18)
        app.state.access.set_admin(password)
        boot = perf_counter()
        async with app.router.lifespan_context(app), httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),base_url="http://127.0.0.1/v1/") as c:
            startup_ms = round((perf_counter()-boot)*1000,1)
            (await c.post("auth/login",json=dict(name="admin",password=password))).raise_for_status()
            text = "研发门禁卡在蓝桥窗口领取。"
            (await c.put("knowledge/document?name=badge.md",content=text.encode())).raise_for_status()

            async def one(i):
                light = i%5>=3
                question = ["研发门禁卡在哪个窗口领取？","门禁卡领取地点在哪里？","研发门禁卡去哪里领？"]
                start = perf_counter()
                r = await c.post("knowledge/keywords" if light else "agent/chat",
                                 json={"query":"门禁卡"} if light else {"question":question[i%5],"policy_only":True})
                data = r.json()
                docs = data.get("retrieval", data)
                valid = (data.get("answer")==text+" [knowledge/badge.md:1]" if model and not light else
                         any(h["text"]==text for h in docs.get("hits",[])))
                return dict(i=i,status=r.status_code,valid=valid,ms=round((perf_counter()-start)*1000,1),
                            trace_id=r.headers['X-Request-ID'],timing=r.headers.get('Server-Timing'),
                            queue_ms=int(r.headers.get("X-Queue-Ms",0)),steps=[s["stage"] for s in data.get("trace",[])])

            for width in ([1,3,5,8,12]*10 if load else [5]*(1 if model else 5)):
                start = perf_counter()
                if series:
                    rows = [await one(n) for n in range(3)]
                    if not all(r["valid"] and "review" in r["steps"] for r in rows):
                        raise RuntimeError(f"Invalid sequential samples: {rows}")
                else:
                    rows = await asyncio.gather(*(one(n) for n in range(width)))
                print(json.dumps(dict(model=model,adaptive=adaptive,prewarmed=getattr(app.state,"prewarmed",False),startup_ms=startup_ms,
                                      wall_ms=round((perf_counter()-start)*1000,1),
                                      valid=sum(r["valid"] for r in rows),rows=rows)),flush=True)
                assert all(r["status"]==429 or (r["status"]==200 and r["valid"]) for r in rows)


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--model",action="store_true")
    parser.add_argument("--prewarm",action="store_true")
    parser.add_argument("--load", action="store_true")
    parser.add_argument("--series", action="store_true")
    parser.add_argument("--report")
    args=parser.parse_args()
    if args.report:
        report(args.report)
        raise SystemExit
    if args.load and (args.model or args.prewarm):
        parser.error("--load is offline only")
    if args.series:
        if not args.model or args.prewarm:
            parser.error("--series requires --model without --prewarm")

        async def compare():
            for idx, adaptive in enumerate((False, True, True, False, False, True)):
                if idx:
                    await asyncio.sleep(8)
                await main(True, False, series=True, adaptive=adaptive)
        asyncio.run(compare())
    else:
        asyncio.run(main(args.model,args.prewarm,args.load))
