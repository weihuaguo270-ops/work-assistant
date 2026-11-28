"""Browser smoke against the FastAPI app, isolated PostgreSQL and model substitutes."""

import os
from uuid import uuid4

from fastapi.testclient import TestClient
import pytest

from react_agent.apps.docs_troubleshoot.cloud_database import CloudDatabase
from react_agent.server import cloud_workspace
from react_agent.server.fastapi_app import create_app


def test_enterprise_workspace_in_chrome(monkeypatch):
    executable = os.environ.get("WORK_ASSISTANT_TEST_CHROME")
    dsn = os.environ.get("WORK_ASSISTANT_TEST_POSTGRES")
    if not executable or not dsn:
        pytest.skip("requires Chrome and an isolated PostgreSQL database")
    playwright_api = pytest.importorskip("playwright.sync_api")
    from tests.apps.docs_troubleshoot.test_team_knowledge import _install_model

    _install_model(monkeypatch)
    monkeypatch.setenv("REACT_AGENT_ALLOWED_HOSTS", "work.test")
    settings = cloud_workspace.CloudSettings(
        CloudDatabase(dsn),
        "https://work.test",
        "https://idp.test",
        "browser-client",
        "fixture",
        "z" * 32,
    )
    test_name = "Browser " + uuid4().hex[:8]
    with (
        TestClient(
            create_app(initialize_runtime=False, cloud=settings), base_url=settings.origin
        ) as admin,
        playwright_api.sync_playwright() as playwright,
    ):
        member = TestClient(admin.app, base_url=settings.origin)
        for client, name in [(admin, test_name), (member, "Member " + test_name)]:
            token = cloud_workspace.start_session(
                settings,
                {
                    "sub": name,
                    "name": name,
                    "email": name.replace(" ", "").lower() + "@test.invalid",
                },
            )
            client.cookies.set(cloud_workspace.COOKIE, token)
            client.headers["Origin"] = settings.origin
        browser = playwright.chromium.launch(
            executable_path=executable, headless=True, args=["--disable-gpu"]
        )
        errors = []

        def connect(client):
            page = browser.new_page(viewport={"width": 1367, "height": 828})
            page.set_default_timeout(10000)
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.on("dialog", lambda dialog: dialog.accept())

            def handle(route):
                request = route.request
                if request.url.endswith("/changes"):
                    route.abort()
                    return  # the interactive loopback preview separately verifies live events
                response = client.request(
                    request.method,
                    request.url,
                    content=request.post_data_buffer,
                    headers={k: v for k, v in request.all_headers().items() if k != "cookie"},
                    follow_redirects=False,
                )
                route.fulfill(
                    status=response.status_code,
                    headers=dict(response.headers),
                    body=response.content,
                )

            page.route("https://work.test/**", handle)
            page.goto(settings.origin + "/ui")
            return page

        page = connect(admin)
        expect = playwright_api.expect
        page.locator("#btn-open-team").click()
        page.get_by_role("button", name="创建团队", exact=True).click()
        page.get_by_label("团队名称", exact=True).fill(test_name)
        page.get_by_role("button", name="创建", exact=True).click()
        page.get_by_role("button", name="进入", exact=True).click()
        page.locator("#tw-manage-current").click()
        expect(page.get_by_label("企业邮箱", exact=True)).to_have_count(0)
        page.get_by_role("button", name="生成一次性邀请码", exact=True).click()
        code = page.get_by_label("本次邀请码", exact=True).input_value()
        assert len(code) >= 40
        member_page = connect(member)
        member_page.locator("#btn-open-team").click()
        member_page.get_by_role("button", name="使用邀请码加入", exact=True).click()
        member_page.get_by_label("团队邀请码", exact=True).fill("invalid-code")
        member_page.get_by_role("button", name="确认加入", exact=True).click()
        expect(member_page.get_by_role("alert")).to_contain_text("邀请码无效")
        member_page.get_by_label("团队邀请码", exact=True).fill(code)
        member_page.get_by_role("button", name="确认加入", exact=True).click()
        expect(member_page.locator("#tw-heading")).to_have_text(test_name)
        expect(member_page.get_by_role("button", name="生成一次性邀请码", exact=True)).to_have_count(0)
        page.get_by_role("dialog").get_by_role("button", name="关闭", exact=True).click()
        page.locator("#tw-manage-current").click()
        expect(page.get_by_label("本次邀请码", exact=True)).to_have_count(0)
        expect(page.get_by_text("已使用", exact=False)).to_be_visible()
        expect(page.get_by_label("Member " + test_name + "的角色", exact=True)).to_be_visible()
        page.get_by_role("dialog").get_by_role("button", name="关闭", exact=True).click()
        team = admin.get("/v1/teams").json()["teams"][0]
        member.post(
            "/v1/docs/personal/ingest",
            json={
                "text": "A document for comparison",
                "title": "Member evidence",
                "tags": ["Data"],
            },
        )
        member_page.reload()
        member_page.get_by_text("Member evidence", exact=True).click()
        expect(member_page.locator("#btn-document-visibility")).to_have_text("仅自己可见")
        member_page.locator("#btn-document-visibility").click()
        member_page.get_by_role("dialog").get_by_label(test_name, exact=True).check()
        member_page.get_by_role("button", name="保存可见范围", exact=True).click()
        expect(member_page.locator("#btn-document-visibility")).to_have_text("团队可见 · 1")
        page.get_by_role("button", name="新建汇总", exact=True).click()
        page.get_by_label("汇总名称", exact=True).fill("Data collection")
        page.get_by_label("主题标签（逗号分隔，任一匹配）", exact=True).fill("Data")
        page.get_by_role("button", name="保存汇总", exact=True).click()
        expect(page.get_by_text("Data collection", exact=True)).to_be_visible()
        member_page.locator("#btn-open-team").click()
        member_page.get_by_role("button", name="进入", exact=True).click()
        expect(member_page.locator("#tw-manage-current")).not_to_be_visible()
        expect(member_page.get_by_role("button", name="新建汇总", exact=True)).not_to_be_visible()
        member_page.get_by_role("button", name="阅读与分析", exact=True).click()
        expect(member_page.locator("#tw-doc-count")).to_contain_text("汇总共 1 份")
        member_page.get_by_label("分析问题", exact=True).fill("Compare the source")
        member_page.locator("#tw-analysis-send").click()
        expect(member_page.locator("#tw-analysis-history")).to_contain_text(
            "Evidence-based comparison."
        )
        expect(member_page.locator("#tw-analysis-status")).to_contain_text("读取 1 份正文")
        member_page.reload()
        member_page.locator("#btn-open-team").click()
        member_page.get_by_role("button", name="进入", exact=True).click()
        member_page.get_by_role("button", name="阅读与分析", exact=True).click()
        expect(member_page.locator("#tw-analysis-history")).to_contain_text(
            "Evidence-based comparison."
        )
        member_page.set_viewport_size({"width": 390, "height": 844})
        assert member_page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        page.get_by_role("button", name="阅读与分析", exact=True).click()
        expect(page.locator("#tw-analysis-history")).not_to_contain_text(
            "Evidence-based comparison."
        )
        expect(page.locator("#tw-session-select option")).to_have_count(1)
        assert errors == [], errors
        browser.close()
