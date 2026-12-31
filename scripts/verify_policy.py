"""Local single-model policy checks, separate from embedding/pgvector acceptance."""
import asyncio
import secrets
import sys
from time import perf_counter
from statistics import median

import httpx

from nanobot.agent.tools._local_memory import available_gib, wait_for_release
from scripts.policy_lab import policy_lab


async def main():
    with policy_lab() as (app, model_name):
        password = secrets.token_urlsafe(22)
        app.state.access.set_admin(password)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url="http://127.0.0.1/v1/") as c:
            (await c.post("auth/login",json={"name":"admin","password":password})).raise_for_status()
            path = "knowledge/document?name=badge.md"
            text = "研发门禁卡在蓝桥窗口领取。"
            saved = (await c.put(path,content=text.encode())).raise_for_status().json()
            times = []
            for i in range(4):
                await wait_for_release()
                free = available_gib() or 0
                print(model_name, "free GiB",round(free,2), flush=True)
                if free < 3.5:
                    raise SystemExit("memory guard")
                t = perf_counter()
                data = (await c.post("agent/chat",json={"policy_only":True,"question":"研发门禁卡在哪个窗口领取？"})).raise_for_status().json()
                elapsed = perf_counter()-t
                stages = [step["stage"] for step in data["trace"]]
                print(data["answer"],stages,round(elapsed,3),flush=True)
                assert data["answer"] == text+" [knowledge/badge.md:1]"
                assert ("review_cache" if i and "--baseline" not in sys.argv else "review") in stages
                times.append(elapsed)
            print("Median seconds, all/repeat", median(times),median(times[1:]))
            if "--baseline" in sys.argv:
                return
            (await c.put(path+"&revision="+saved["revision"]+"&end=2020-01-01",content=text.encode())).raise_for_status()
            result=(await c.post("agent/chat",json={"policy_only":True,"question":"研发门禁卡在哪个窗口领取？"})).json()
            assert result["answer"]=="资料不足。", result["answer"]
            print("expiry OK")


if __name__ == "__main__":
    asyncio.run(main())
