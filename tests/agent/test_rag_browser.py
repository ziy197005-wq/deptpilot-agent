"""Optional Chrome acceptance test with isolated users, cookies and documents."""
import secrets
import socket
import threading
import time

import pytest
import uvicorn

from nanobot.providers.rag_chat import AgentSettings
from nanobot.rag_api import create_app
from nanobot.rag_config import load_config

pw = pytest.importorskip("playwright.sync_api")


@pytest.fixture
def lab(tmp_path, monkeypatch):
    monkeypatch.delenv("NANOBOT_RAG_PASSWORD", raising=False)
    config = load_config()
    config.agents.defaults.workspace = str(tmp_path / "workspace")
    app = create_app(config, AgentSettings(tool_transport="stdio"), offline=True)
    password = secrets.token_urlsafe(20)
    app.state.access.set_admin(password)
    server = uvicorn.Server(uvicorn.Config(app, access_log=False, log_level="warning"))
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        try:
            for _ in range(200):
                if server.started or not thread.is_alive():
                    break
                time.sleep(.05)
            assert server.started
            yield f"http://127.0.0.1:{sock.getsockname()[1]}", password, app.state.access
        finally:
            server.should_exit = True
            thread.join(10)
            assert not thread.is_alive()


def test_employee_workflow(lab):
    url, password, access = lab
    expect = pw.expect
    with pw.sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel="chrome")
        errors = []
        employee, admin = browser.new_page(), browser.new_page()
        for page in (employee, admin):
            page.set_default_timeout(10000)
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.on("dialog", lambda dialog: dialog.accept("请重新核验") if dialog.type=="prompt" else dialog.accept())
            page.goto(url)

        def submit(page, user, signup=False):
            page.fill("#name", user)
            page.fill("#password", password)
            if signup:
                page.fill("#department", "研发")
                page.fill("#confirmation", password)
            page.click("#submit")

        employee.click("#signup")
        submit(employee, "测试员工", True)
        expect(employee.locator("#message")).to_contain_text("申请已提交")
        submit(employee, "测试员工")
        expect(employee.locator("#message")).to_contain_text("待管理员审核")
        submit(admin, "admin")
        admin.click('[data-view="users"]')
        member = admin.locator("article").filter(has_text="测试员工")
        member.locator("select").select_option("editor")
        member.get_by_text("批准注册").click()
        expect(member).to_contain_text("已启用")
        submit(employee, "测试员工")
        employee.wait_for_url(url + "/chat")
        employee.goto(url + "/admin")
        expect(employee).to_have_url(url + "/chat")
        employee.goto(url + "/knowledge")
        text = "新员工门禁卡请在蓝桥窗口领取。"
        with employee.expect_file_chooser() as chooser:
            employee.click("#upload")
        chooser.value.set_files({"name": "badge.md", "mimeType": "text/markdown", "buffer": text.encode()})
        expect(employee.locator("#text")).to_have_value(text)
        employee.click("#save")
        expect(employee.locator("#message")).to_contain_text("已保存")
        employee.click('[data-tab="edit"]')
        employee.click("#remove")
        expect(employee.locator("#message")).to_contain_text("请说明删除原因")
        employee.fill("#reason", "已合并到入职手册")
        employee.click("#remove")
        expect(employee.locator("#message")).to_contain_text("审批截止")
        deadline = employee.inner_text("#message").split("审批截止 ")[1].split("，")[0]
        admin.click('[data-view="approvals"]')
        approval = admin.locator("article").filter(has_text="badge.md")
        expect(approval).to_contain_text("审批截止 " + deadline)
        expect(approval).to_contain_text("已合并到入职手册")
        with access.db() as db:
            db.execute("UPDATE approvals SET created=datetime('now','-16 minutes')")
        admin.click("#refresh")
        expect(approval).to_contain_text("已过期")
        expect(approval.get_by_text("批准删除")).to_have_count(0)

        def ask():
            employee.goto(url + "/chat")
            employee.select_option("#mode", "policy")
            employee.fill("#question", "新员工门禁卡")
            employee.click("#send")

        ask()
        quote = employee.locator("blockquote")
        expect(quote).to_contain_text(text)
        expect(quote).to_contain_text("badge.md · 第 1 行")
        employee.get_by_role("button", name="有帮助", exact=True).click()
        expect(employee.locator("#log")).to_contain_text("已提交反馈")
        employee.goto(url + "/knowledge")
        employee.click('[data-tab="edit"]')
        employee.fill("#reason", "重新申请")
        employee.click("#remove")
        expect(employee.locator("#message")).to_contain_text("审批截止")
        ask()
        expect(quote).to_contain_text(text)
        admin.click("#refresh")
        approval.get_by_text("批准删除").click()
        expect(approval.filter(has_text="已删除")).to_have_count(1)
        ask()
        expect(employee.get_by_text("没有匹配的原文", exact=False)).to_be_visible()
        employee.goto(url + "/knowledge")
        employee.click("#history")
        employee.locator("#versions button").first.click()
        expect(employee.locator("#text")).to_have_value(text)
        employee.fill("#end", "2000-01-01")
        employee.click("#save")
        expect(employee.locator("#files")).to_contain_text("有效期外")
        admin.click('[data-view="audit"]')
        audit = admin.locator("#rows")
        expect(audit).to_contain_text("DELETE /v1/knowledge/document")
        expect(audit).to_contain_text("POST /v1/admin/approvals/")
        expect(audit).not_to_contain_text(text)
        expect(audit).not_to_contain_text("已合并到入职手册")
        admin.fill("#q", "badge.md")
        admin.get_by_role("button", name="查询").click()
        expect(audit).not_to_contain_text("POST /v1/admin/approvals/")
        expect(audit).to_contain_text("badge.md")
        admin.click("#clear")
        expect(audit).to_contain_text("POST /v1/admin/approvals/")
        admin.click('[data-view="users"]')
        member.locator("select").select_option("reader")
        member.get_by_text("保存权限").click()
        expect(member.locator("small")).to_contain_text("只读")
        employee.goto(url + "/knowledge")
        employee.wait_for_url(url + "/login?next=/knowledge")
        submit(employee, "测试员工")
        expect(employee.locator("#identity")).to_contain_text("只读")
        expect(employee.locator("#upload")).to_be_hidden()
        expect(employee.locator("#new")).to_be_hidden()
        employee.goto(url + "/work")
        employee.fill("#detail", "补贴政策缺失")
        employee.get_by_text("确认提交").click()
        expect(employee.locator("#list")).to_contain_text("待补充知识")
        admin.goto(url + "/work")
        expect(admin.locator("#stats")).to_contain_text("待补充知识 1")
        expect(admin.locator("#stats")).to_contain_text("累计有帮助 1")
        admin.get_by_text("答复并标记解决").click()
        expect(admin.locator("#list")).to_contain_text("已答复")
        employee.click("#reload")
        expect(employee.locator("#list")).to_contain_text("请重新核验")
        employee.get_by_text("仍未解决").click()
        expect(employee.locator("#list")).to_contain_text("待补充知识")
        assert not errors
        browser.close()
