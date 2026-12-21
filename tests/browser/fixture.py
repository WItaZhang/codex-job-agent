"""Real, synthetic, empty-profile browser using product launch/identity code; local pages only."""

import base64

import pytest

from intent_job_agent.browser import browser_session, watchdog
from intent_job_agent.store import Store
from tests.support import settings


def start_owned(tmp_path, playwright):
    cfg = settings()
    cfg = cfg.model_copy(
        update={
            "storage": cfg.storage.model_copy(update={"data_dir": str(tmp_path), "db_path": str(tmp_path / "coord.db")})
        }
    )
    store = Store(cfg.storage.db_path, cfg)
    store.begin_activity(watchdog.me(), "form_fill", run_id="synthetic-fixture")
    store.db.close()
    cfg = cfg.model_copy(
        update={
            "apply": cfg.apply.model_copy(
                update={"browser_executable": playwright.chromium.executable_path, "browser_headless": True}
            )
        }
    )
    binding = browser_session.ensure(cfg)
    browser = browser_session.connect(playwright, binding, expected=browser_session.scope(cfg))
    return browser.contexts[0], binding


def finish_owned(binding):
    browser_session.close(binding, expected=(binding.root, binding.db_path), timeout=3)


def binding(tmp_path, monkeypatch):
    root = tmp_path / "workspace"
    profile = root / "browser" / "profile"
    profile.mkdir(parents=True)
    (profile / "DevToolsActivePort").write_text("43123\n/devtools/browser/synthetic-guid\n")
    b = browser_session.BrowserBinding(
        root=str(root),
        profile=str(profile),
        generation="synthetic",
        pid=123,
        started="synthetic-start",
        endpoint="ws://127.0.0.1:43123/devtools/browser/synthetic-guid",
        owner_pid=456,
        owner_started="owner-start",
        db_path=str(root / "state.db"),
    )
    proc = watchdog.Proc(123, 1, 123, b.started, f"chrome --user-data-dir={profile} --remote-debugging-port=0")
    monkeypatch.setattr(watchdog, "processes", lambda: {123: proc})
    return b


@pytest.fixture(scope="module")
def chromium(tmp_path_factory):
    sync_api = pytest.importorskip("playwright.sync_api")
    root = tmp_path_factory.mktemp("synthetic-readback")
    with sync_api.sync_playwright() as p:
        context, binding = start_owned(root, p)
        browser = context.browser
        page = context.new_page()
        page.route("**/*", lambda route: route.continue_() if route.request.url.startswith("data:") else route.abort())
        try:
            yield browser, page, binding
        finally:
            finish_owned(binding)


def pixel(browser, png: bytes, x: float, y: float) -> list[int]:
    """The RGBA pixel at (x, y) of a PNG, decoded by the browser itself."""
    pg = browser.new_page()
    try:
        url = "data:image/png;base64," + base64.b64encode(png).decode()
        return pg.evaluate(
            """async ([url, x, y]) => {
                const img = new Image(); img.src = url; await img.decode();
                const c = document.createElement("canvas"); c.width = img.width; c.height = img.height;
                const g = c.getContext("2d"); g.drawImage(img, 0, 0);
                return Array.from(g.getImageData(x, y, 1, 1).data);
            }""",
            [url, int(x), int(y)],
        )
    finally:
        pg.close()
