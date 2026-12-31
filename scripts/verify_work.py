"""Real model reads the policy, humans retain exclusive control of approvals."""
import asyncio
import secrets
from contextlib import AsyncExitStack

import httpx

from nanobot.agent.tools._local_memory import wait_for_release, available_gib
from scripts.policy_lab import policy_lab


async def main():
    with policy_lab() as (app, _):
        async with AsyncExitStack() as stack:
            async def account(name, admin=None):
                user = await stack.enter_async_context(httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app),base_url="http://127.0.0.1/v1/"))
                credentials = {"name":name, "password":secrets.token_urlsafe(24)}
                if admin:
                    (await user.post("auth/register",json=dict(credentials,department="研发"))).raise_for_status()
                    (await admin.put("admin/users/"+name,json={
                        "department":"研发","role":"editor","action":"approve"})).raise_for_status()
                else:
                    app.state.access.set_admin(credentials["password"])
                (await user.post("auth/login",json=credentials)).raise_for_status()
                return user

            async def ask(question, expected):
                if not await wait_for_release() or not available_gib():
                    raise SystemExit("Memory guard")
                data = (await staff.post("agent/chat",json={"policy_only":True,"question":question})).raise_for_status().json()
                print(data["answer"],[s["stage"] for s in data["trace"]],flush=True)
                assert data["answer"] == expected and data["tools"] == ["knowledge_search"]
                if expected != "资料不足。":
                    assert any(s["stage"]=="review" for s in data["trace"])

            admin = await account("admin")
            staff = await account("staff",admin)
            lead = await account("manager",admin)
            (await admin.put("admin/lead/manager?enabled=true")).raise_for_status()
            gap = (await staff.post("work",json={"kind":"gap","detail":"缺少请假流程"})).json()
            path = "knowledge/document?name=rules.md"
            text = "请假申请由部门负责人初审，管理员终审。"
            saved = (await staff.put(path,content=text.encode())).raise_for_status().json()
            version = path+"&revision="+saved["revision"]
            (await staff.put(version+"&end=2000-01-01",content=text.encode())).raise_for_status()
            question = "请假申请由谁初审？"
            await ask(question,"资料不足。")
            old = (await staff.get("knowledge/versions?number=1")).json()
            (await staff.put(version,content=old["text"].encode())).raise_for_status()
            await ask(question,text+" [knowledge/rules.md:1]")
            (await admin.post("work/"+str(gap["id"]),json={"action":"resolve","note":"已恢复规定"})).raise_for_status()
            expense = "报销申请由部门负责人初审，管理员终审。"
            (await staff.put(version,content=expense.encode())).raise_for_status()
            await ask("报销申请由谁初审？",expense+" [knowledge/rules.md:1]")
            for body in [dict(kind="leave",start="2027-06-01",end="2027-06-02"),dict(kind="expense",cents=1100)]:
                ticket = (await staff.post("work",json=dict(body,detail="演示"))).raise_for_status().json()
                for actor, expected in [(lead,"admin"),(admin,"approved")]:
                    result = await actor.post("work/"+str(ticket["id"]),json={"action":"approve"})
                    assert result.json()["status"] == expected
            board=(await admin.get("work")).json()
            assert [t["status"] for t in board["items"]] == ["approved","approved","resolved"]
            assert board["stats"]["POST /v1/agent/chat"] == 3
            print("Workflow, restore, dashboard OK")


if __name__ == "__main__":
    asyncio.run(main())
