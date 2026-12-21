"""Offline ranking pages. One synthetic posting has two source IDs and hostile text."""

from pathlib import Path

import pytest

from intent_job_agent.domain import Job
from intent_job_agent.shortlist import big_company_html
from tests.browser.fixture import chromium as chromium
from tests.support import make_box

DAY = "2026-12-20"
TITLE = 'ML Engineer <img src=x onerror="window.injected=true"> & Ranking'


def render(tmp_path, kind):
    job = Job(
        id="alpha",
        title=TITLE,
        company="Synthetic Office",
        location="Austin, TX",
        url="https://jobs.example.test/open?id=123&from=x",
        tags=[],
    )
    if kind == "big":
        path = tmp_path / "big.html"
        row = dict(job=job, direction="agent", level="new_grad", shown="91", first_seen=DAY, reason="合成岗位")
        meta = {"new": 1, "judged": 1, "excluded": 0, "errors": [{"source": "sample", "error": "<b>{{rows}}</b>"}]}
        big_company_html.write(path, DAY, [row], meta)
        return path, None
    box = make_box(tmp_path)
    for key in ("alpha", "second-source"):
        box.store.add_job(job.model_copy(update={"id": key}))
        box.store.set_job_tags(key, ["role.ml_engineering", "location.us.austin"])
    result = box.build_apply_list(DAY)
    assert result["pending"] == 1
    return Path(result["files"]["html"]), box


@pytest.mark.parametrize(("kind", "prefix"), [("main", "job-ranking-status-v2:"), ("big", "big-company-status-v1:")])
def test_personal_marks_survive_reload_and_stay_browser_local(chromium, tmp_path, kind, prefix):
    path, box = render(tmp_path, kind)
    browser, _, _ = chromium
    page = browser.new_page(viewport={"width": 390, "height": 844})
    try:
        page.route("**/*", lambda r: r.continue_() if r.request.url.startswith("file:") else r.abort())
        page.goto(path.as_uri())
        link = page.get_by_role("link", name=TITLE)
        assert link.count() == 1 and not page.evaluate("window.injected")
        assert "noreferrer" in link.get_attribute("rel")
        assert "仅保存在" in page.locator("body").inner_text()
        assert page.get_by_role("heading", level=1).inner_text() == ("岗位总榜" if box else "大公司榜单")
        if not box:
            assert "<b>{{rows}}</b>" in page.locator("body").inner_text()
        applied, dismissed = page.get_by_role("checkbox").all()
        for element in (link, applied, dismissed):
            rect = element.bounding_box()
            assert 0 <= rect["x"] < rect["x"] + rect["width"] <= 390
        applied.check()
        dismissed.check()
        assert not applied.is_checked() and dismissed.is_checked()
        marks = page.evaluate("prefix => JSON.parse(localStorage[prefix + location.pathname])", prefix)
        assert dict(marks) == dict.fromkeys(["alpha", "second-source"] if box else ["alpha"], "dismissed")
        page.reload()
        assert not link.is_visible()
        page.locator('[data-view="dismissed"]').click()
        assert dismissed.is_checked()
        dismissed.uncheck()
        page.reload()
        assert link.is_visible() and not applied.is_checked()
        if box:
            assert box.build_apply_list(DAY)["pending"] == 1 and not box.store.labels()
    finally:
        page.close()


def test_existing_applied_marks_migrate_without_losing_another_source(chromium, tmp_path):
    path, _ = render(tmp_path, "main")
    browser, _, _ = chromium
    page = browser.new_page()
    try:
        page.goto(path.as_uri())
        page.evaluate("localStorage['job-ranking-applied-v1:' + location.pathname] = JSON.stringify(['second-source'])")
        page.reload()
        page.locator('[data-view="applied"]').click()
        assert page.locator('[data-status="applied"]').is_checked()
        page.locator('[data-status="applied"]').uncheck()
        page.reload()
        assert page.get_by_role("link").is_visible()
    finally:
        page.close()


def test_restricted_storage_keeps_the_ranking_readable(chromium, tmp_path):
    path, _ = render(tmp_path, "main")
    browser, _, _ = chromium
    page = browser.new_page(viewport={"width": 320, "height": 520})
    try:
        page.add_init_script("Object.defineProperty(window, 'localStorage', {get() {throw Error('blocked')}})")
        page.goto(path.as_uri())
        assert page.get_by_role("alert").is_visible()
        assert page.get_by_role("link").is_visible()
        assert all(box.is_disabled() for box in page.get_by_role("checkbox").all())
        assert page.evaluate("document.documentElement.scrollWidth") <= 320
        page.locator('[data-view="dismissed"]').click()
        assert page.get_by_role("status").is_visible()
        assert not page.get_by_role("link").is_visible()
    finally:
        page.close()


@pytest.mark.parametrize("url", ["javascript:alert('hello')", "file:///tmp/test", "https://[", ""])
def test_non_web_and_malformed_urls_are_plain_titles(tmp_path, url):
    from bs4 import BeautifulSoup

    job = Job(id="a", title=TITLE, company="Synthetic", location="", url=url, tags=[])
    row = dict(job=job, direction="agent", level="mid", shown="88", first_seen=DAY, reason="合成")
    path = tmp_path / "big.html"
    big_company_html.write(path, DAY, [row], {"new": 1, "judged": 1, "excluded": 0, "errors": []})
    page = BeautifulSoup(path.read_text(encoding="utf-8"), "html.parser")
    assert page.select_one("td.title").text == TITLE
    assert not page.select("td a, td img")
