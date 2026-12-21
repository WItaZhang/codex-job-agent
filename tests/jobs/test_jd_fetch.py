"""JD fetch reliability. All data here is SYNTHETIC and offline.

LinkedIn pages are served by a fake session handed to JobSpy's real LinkedIn scraper; official boards are served by
httpx.MockTransport. Nothing here reaches LinkedIn or any board.
"""

import sqlite3
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from urllib.parse import urlsplit

import httpx
import pandas as pd
import pytest
import yaml
from jobspy.linkedin import LinkedIn
from jobspy.model import ScraperInput
from requests import Response

from intent_job_agent import applypilot_bridge as bridge
from intent_job_agent.jobs import jd_fetch
from intent_job_agent.store import Store
from intent_job_agent.tools import SCHEDULED_TOOLS, TOOL_TIERS, Toolbox
from intent_job_agent.vendor.applypilot.discovery import jobspy as ap_jobspy
from intent_job_agent.vendor.applypilot.enrichment import detail as ap_detail
from tests.support import BASE_INTENT, BASE_VOCAB, ROOT, settings

FIX = yaml.safe_load((ROOT / "tests/fixtures/jd_fetch.synthetic.yaml").read_text(encoding="utf-8"))
LI = "https://www.linkedin.com"


def view(job_id: int | str) -> str:
    return f"{LI}/jobs/view/{job_id}"


def quick(s=None, **jd_backfill):
    """Settings with no waiting, so tests run fast; the defaults are checked separately."""
    s = s or settings()
    d = s.discovery
    return s.model_copy(
        update={
            "discovery": d.model_copy(
                update={
                    "linkedin_detail": d.linkedin_detail.model_copy(update={"delay_seconds": 0, "jitter_seconds": 0}),
                    "jd_backfill": d.jd_backfill.model_copy(update={"request_delay_seconds": 0, **jd_backfill}),
                }
            )
        }
    )


# Fakes


class Page:
    """What a requests response looks like to JobSpy's LinkedIn scraper."""

    def __init__(self, status: int = 200, text: str = "", url: str | None = None):
        self.status_code, self.text, self.url, self.headers = status, text, url, {}


class FakeSession:
    """LinkedIn served from a dict: job id -> Page, or an exception to raise. Records every request."""

    def __init__(self, pages: dict):
        self.pages, self.requested = pages, []
        self.headers = {}

    def get(self, url, **kwargs):
        self.requested.append(url)
        job_id = urlsplit(url).path.rsplit("/", 1)[-1]
        page = self.pages[job_id]
        if isinstance(page, Exception):
            raise page
        if page.url is None:
            page.url = url
        return page


def ok() -> Page:
    return Page(200, FIX["linkedin_page"])


def scraper(pages: dict) -> LinkedIn:
    li = LinkedIn()
    li.session = FakeSession(pages)
    li.scraper_input = ScraperInput(fetch_description=True)
    return li


class FakeLinkedInSearch:
    """Stands in for jobspy.scrape_jobs: every row is a LinkedIn card whose details JobSpy's own scraper reads."""

    def __init__(self, cards: list[dict], pages: dict):
        self.cards, self.pages, self.sessions = cards, pages, []

    def __call__(self, **kwargs):
        li = scraper(self.pages)
        self.sessions.append(li.session)
        rows = []
        for card in self.cards:
            details = li._fetch_details(card["id"])
            rows.append(
                {
                    "site": "linkedin",
                    "job_url": view(card["id"]),
                    "title": card.get("title", "Machine Learning Engineer"),
                    "company": card.get("company", "Example Labs"),
                    "location": card.get("location", "San Francisco, CA, USA"),
                    "is_remote": False,
                    "description": details.get("description"),
                }
            )
        return pd.DataFrame(rows)

    @property
    def requested(self) -> list[str]:
        return [url for session in self.sessions for url in session.requested]


class Boards:
    """Official boards served offline: (method, url without query) -> (status, json). Records every request."""

    def __init__(self, routes: dict | None = None):
        self.routes = dict(routes or {})
        self.requests: list[tuple[str, str]] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        url = str(request.url).split("?", 1)[0]
        self.requests.append((request.method, url))
        status, body = self.routes.get((request.method, url), (404, {"error": "not found"}))
        return httpx.Response(status, json=body)

    def client(self) -> httpx.Client:
        return httpx.Client(transport=httpx.MockTransport(self.handler))

    @property
    def hosts(self) -> set[str]:
        return {urlsplit(url).hostname for _, url in self.requests}


GREENHOUSE = "https://boards-api.greenhouse.io/v1/boards/{}/jobs"
ASHBY = "https://api.ashbyhq.com/posting-api/job-board/{}"
LEVER = "https://api.lever.co/v0/postings/{}"


# Workspace


@pytest.fixture(autouse=True)
def no_llm_keys(monkeypatch):
    for key in ("GEMINI_API_KEY", "OPENAI_API_KEY", "LLM_URL", "INTENT_AGENT_PROXY"):
        monkeypatch.delenv(key, raising=False)


def make_box(tmp_path, s=None, client=None) -> Toolbox:
    data = tmp_path / "data"
    data.mkdir(exist_ok=True)
    s = s or quick()
    box = Toolbox(s, Store(tmp_path / "agent.sqlite", s), data_dir=data, http_client=client)
    (data / "intent.yaml").write_text(
        yaml.safe_dump({"intent": BASE_INTENT, "vocabulary": BASE_VOCAB}, allow_unicode=True), encoding="utf-8"
    )
    box.initialize_intent(str(data / "intent.yaml"))
    (data / "searches.yaml").write_text(
        yaml.safe_dump(
            {
                "queries": [{"query": "machine learning engineer", "tier": 1}],
                "locations": [{"location": "San Francisco, CA", "remote": False}],
            }
        ),
        encoding="utf-8",
    )
    return box


@pytest.fixture
def box(tmp_path):
    return make_box(tmp_path)


def stage_db(box) -> Path:
    bridge.configure(box.data_dir, box.settings)
    return bridge.staging_dir(box.data_dir, box.settings) / "applypilot.db"


def put(box, url, *, site="linkedin", title="Machine Learning Engineer", company="Example Labs",
        location="San Francisco, CA, USA", text=None, when=None, strategy="jobspy") -> None:  # fmt: skip
    """A row in ApplyPilot's working DB as JobSpy stored it (company beside it, as the bridge records it)."""
    when = when or datetime.now(UTC).isoformat()
    db = sqlite3.connect(stage_db(box))
    with db:
        db.execute(
            "INSERT INTO jobs (url, title, description, location, site, strategy, discovered_at, full_description, "
            "detail_scraped_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (url, title, text, location, site, strategy, when, text, when if text else None),
        )
        db.execute("CREATE TABLE IF NOT EXISTS intent_agent_company (url TEXT PRIMARY KEY, company TEXT)")
        if company:
            db.execute("INSERT INTO intent_agent_company (url, company) VALUES (?, ?)", (url, company))
    db.close()


def staged(box, url) -> sqlite3.Row:
    db = sqlite3.connect(stage_db(box))
    db.row_factory = sqlite3.Row
    try:
        return db.execute("SELECT * FROM jobs WHERE url = ?", (url,)).fetchone()
    finally:
        db.close()


def job_at(box, url):
    (job,) = [job for job in box.store.jobs() if job.url == url]
    return job


def discover(box, **kwargs):
    kwargs = {"sources": ["jobspy"], "enrich": False, "wait": True, **kwargs}
    result = box.discover_jobs(**kwargs)
    assert result["status"] == "done", result
    return result


# LinkedIn detail requests


def test_defaults_wait_six_to_nine_seconds_between_details():
    d = settings().discovery.linkedin_detail
    assert (d.delay_seconds, d.jitter_seconds) == (6, 3)


def test_detail_requests_wait_a_jittered_interval_between_them(box):
    waits, ranges = [], []
    s = box.settings
    s = s.model_copy(
        update={
            "discovery": s.discovery.model_copy(
                update={"linkedin_detail": s.discovery.linkedin_detail.model_copy(update={"delay_seconds": 6})}
            )
        }
    )
    li = scraper({"1": ok(), "2": ok(), "3": ok()})

    def uniform(low, high):
        ranges.append((low, high))
        return low + 1.5

    with jd_fetch.paced_linkedin(stage_db(box), s, sleep=waits.append, uniform=uniform) as gate:
        details = [li._fetch_details(n) for n in ("1", "2", "3")]
    assert all("SYNTHETIC posting" in d["description"] for d in details)
    assert waits == [7.5, 7.5]  # between requests, never before the first
    assert ranges == [(6, 6 + s.discovery.linkedin_detail.jitter_seconds)] * 2
    assert gate.report()["requested"] == 3 and gate.report()["with_text"] == 3
    assert gate.report()["blocked"] is None


@pytest.mark.parametrize(
    ("page", "reason"),
    [
        (Page(429), "rate_limited"),
        (Page(999), "rate_limited"),
        (Page(200, "<html>sign in</html>", url=f"{LI}/authwall?trk=x"), "authwall"),
        (Page(200, "<html>log in</html>", url=f"{LI}/uas/login?session_redirect=x"), "authwall"),
        (Page(200, "<html>check</html>", url=f"{LI}/checkpoint/challenge/x"), "captcha"),
        (Page(200, FIX["linkedin_captcha_page"]), "captcha"),
    ],
)
def test_first_block_stops_every_remaining_detail_request(box, page, reason):
    li = scraper({"1": ok(), "2": page, "3": ok(), "4": ok()})
    with jd_fetch.paced_linkedin(stage_db(box), box.settings, sleep=lambda _: None) as gate:
        details = [li._fetch_details(n) for n in ("1", "2", "3", "4")]
    assert li.session.requested == [view(1), view(2)]
    assert details[0]["description"] and details[1:] == [{}, {}, {}]
    report = gate.report()
    assert report["blocked"] == {"reason": reason, "request": 2}
    assert report["pending"] == 3 and report["with_text"] == 1
    assert jd_fetch.pending_reasons(stage_db(box)) == {
        view(2): reason,
        view(3): "skipped_after_block",
        view(4): "skipped_after_block",
    }


@pytest.mark.parametrize(
    ("page", "reason"),
    [
        (Page(404), "http_404"),
        (Page(500), "http_500"),
        (Page(200, "<html></html>", url=f"{LI}/jobs/search?currentJobId=2"), "redirect"),
        (Page(200, FIX["linkedin_page_without_description"]), "empty_page"),
        (ConnectionError("reset"), "error"),
    ],
)
def test_other_failures_mark_only_that_job_and_reading_goes_on(box, page, reason):
    li = scraper({"1": ok(), "2": page, "3": ok()})
    with jd_fetch.paced_linkedin(stage_db(box), box.settings, sleep=lambda _: None) as gate:
        details = [li._fetch_details(n) for n in ("1", "2", "3")]
    assert li.session.requested == [view(1), view(2), view(3)]
    assert details[1] == {} and details[2]["description"]
    assert gate.report()["blocked"] is None
    assert jd_fetch.pending_reasons(stage_db(box)) == {view(2): reason}


def test_jobs_already_stored_with_text_are_not_requested_again(box):
    put(box, view(1), text="SYNTHETIC text read on an earlier day. " * 10)
    li = scraper({"1": ok(), "2": ok()})
    with jd_fetch.paced_linkedin(stage_db(box), box.settings, sleep=lambda _: None) as gate:
        li._fetch_details("1")
        li._fetch_details("2")
    assert li.session.requested == [view(2)]
    assert gate.report()["skipped_known"] == 1


def test_jobspy_is_back_to_its_own_reader_after_the_run(box):
    original = LinkedIn._fetch_details
    with jd_fetch.paced_linkedin(stage_db(box), box.settings, sleep=lambda _: None):
        assert LinkedIn._fetch_details is not original
    assert LinkedIn._fetch_details is original


# 1 + 2 through discovery: pending, not empty


def test_blocked_linkedin_jobs_are_stored_as_jd_pending(box, monkeypatch):
    search = FakeLinkedInSearch([{"id": 1}, {"id": 2}, {"id": 3}], {"1": ok(), "2": Page(429), "3": ok()})
    monkeypatch.setattr(ap_jobspy, "scrape_jobs", search)
    result = discover(box, backfill=False)
    detail = result["sources"]["jobspy"]["linkedin_detail"]
    assert detail["blocked"] == {"reason": "rate_limited", "request": 2}
    assert search.requested == [view(1), view(2)]
    first, second, third = (job_at(box, view(n)) for n in (1, 2, 3))
    assert first.description and "jd_status" not in first.attributes
    assert second.description == "" and second.attributes["jd_status"] == "pending"
    assert third.description == "" and third.attributes["jd_status"] == "pending"


@pytest.mark.parametrize("status", [404, 429])
def test_applypilot_enrichment_always_skips_linkedin(box, monkeypatch, status):
    search = FakeLinkedInSearch([{"id": 1}, {"id": 2}], {"1": Page(status), "2": ok()})
    monkeypatch.setattr(ap_jobspy, "scrape_jobs", search)
    put(box, "https://www.indeed.com/viewjob?jk=synthetic7", site="indeed", text="short")
    put(box, view(9))
    db = sqlite3.connect(stage_db(box))
    with db:  # an Indeed row with only a snippet waits for enrichment
        db.execute("UPDATE jobs SET detail_scraped_at = 'old' WHERE url=?", (view(9),))
        db.execute("UPDATE jobs SET full_description = NULL, detail_scraped_at = NULL WHERE site = 'indeed'")
    db.close()
    read = []

    def scrape_site_batch(conn, site, jobs, delay=2.0, max_jobs=None):
        read.extend(url for url, _ in jobs)
        return {"processed": len(jobs), "ok": 0, "partial": 0, "error": len(jobs), "tiers": {}}

    monkeypatch.setattr(ap_detail, "scrape_site_batch", scrape_site_batch)
    discover(box, enrich=True, backfill=False)
    assert staged(box, view(9))["detail_scraped_at"] == "old"
    assert read == ["https://www.indeed.com/viewjob?jk=synthetic7"]
    assert "linkedin" not in ap_detail.SKIP_DETAIL_SITES  # only for that run


def test_text_read_on_a_later_search_fills_the_pending_job(box, monkeypatch):
    monkeypatch.setattr(ap_jobspy, "scrape_jobs", FakeLinkedInSearch([{"id": 1}], {"1": Page(429)}))
    discover(box, backfill=False)
    assert job_at(box, view(1)).attributes["jd_status"] == "pending"
    monkeypatch.setattr(ap_jobspy, "scrape_jobs", FakeLinkedInSearch([{"id": 1}], {"1": ok()}))
    discover(box, backfill=False)
    job = job_at(box, view(1))
    assert "SYNTHETIC posting" in job.description and "jd_status" not in job.attributes
    assert "SYNTHETIC posting" in staged(box, view(1))["full_description"]
    assert jd_fetch.pending_reasons(stage_db(box)) == {}


def test_empty_linkedin_jobs_from_before_are_pending_and_other_sources_have_none(box):
    put(box, view(9), text=None)
    put(box, "https://www.glassdoor.com/job-listing/j?jl=9", site="glassdoor", text=None)
    put(box, "https://www.indeed.com/viewjob?jk=9", site="indeed", text="SYNTHETIC text. " * 20)
    bridge.sync(box.store, box.data_dir, box.settings)
    assert job_at(box, view(9)).attributes["jd_status"] == "pending"
    assert job_at(box, "https://www.glassdoor.com/job-listing/j?jl=9").attributes["jd_status"] == "none"
    assert "jd_status" not in job_at(box, "https://www.indeed.com/viewjob?jk=9").attributes


# 2. downstream tells pending from none


def test_show_job_and_the_tagging_queue_say_what_jd_a_job_has(box):
    put(box, view(9), text=None)
    put(box, "https://www.glassdoor.com/job-listing/j?jl=9", site="glassdoor", text=None)
    put(box, "https://www.indeed.com/viewjob?jk=9", site="indeed", text="SYNTHETIC text. " * 20)
    bridge.sync(box.store, box.data_dir, box.settings)
    pending, none, present = (
        job_at(box, u).id
        for u in (view(9), "https://www.glassdoor.com/job-listing/j?jl=9", "https://www.indeed.com/viewjob?jk=9")
    )
    assert box.show_job(pending)["jd"] == {"status": "pending", "source": None}
    assert box.show_job(none)["jd"] == {"status": "none", "source": None}
    assert box.show_job(present)["jd"] == {"status": "present", "source": None}
    listed = {j["job_id"]: j["jd_status"] for j in box.list_untagged_jobs(limit=10)["jobs"]}
    assert listed == {pending: "pending", none: "none", present: "present"}
    rules = box.get_tagging_rules()["general"]
    assert "JD" in rules and "title" in rules


# 3. official boards


def greenhouse_board(token="examplelabs"):
    return {("GET", GREENHOUSE.format(token)): (200, FIX["greenhouse_board"])}


def backfill(box, boards: Boards, **kwargs):
    return jd_fetch.backfill(stage_db(box), box.data_dir, box.settings, client=boards.client(), **kwargs)


def test_pending_job_takes_the_text_of_the_same_posting_on_a_guessed_greenhouse_board(box):
    put(box, view(1))  # Example Labs, Machine Learning Engineer, San Francisco
    boards = Boards(greenhouse_board())
    report = backfill(box, boards)
    assert report["filled"] == 1 and report["still_pending"] == 0
    row = staged(box, view(1))
    assert row["full_description"].startswith("SYNTHETIC official posting")
    assert jd_fetch.official_sources(stage_db(box)) == {
        view(1): "https://job-boards.greenhouse.io/examplelabs/jobs/4001"
    }
    assert "www.linkedin.com" not in boards.hosts
    bridge.sync(box.store, box.data_dir, box.settings)
    job = job_at(box, view(1))
    assert job.description.startswith("SYNTHETIC official posting")
    assert job.attributes["jd_status"] == "official"
    assert job.attributes["jd_source"] == "https://job-boards.greenhouse.io/examplelabs/jobs/4001"
    assert box.show_job(job.id)["jd"] == {
        "status": "official",
        "source": "https://job-boards.greenhouse.io/examplelabs/jobs/4001",
    }


@pytest.mark.parametrize(
    ("title", "location", "reason"),
    [
        ("Machine Learning Engineer", "Seattle, WA, USA", "no_match"),  # same title, other city
        ("Senior Machine Learning Engineer", "San Francisco, CA, USA", "no_match"),  # no fuzzy titles
        ("Machine Learning Engineer", "", "no_match"),  # an unknown place is not a match
        ("Machine Learning Engineer", "United States", "no_match"),  # on-site postings, not remote
    ],
)
def test_no_sure_match_keeps_the_job_pending(box, title, location, reason):
    put(box, view(1), title=title, location=location)
    report = backfill(box, Boards(greenhouse_board()))
    assert report["filled"] == 0 and report["by_reason"] == {reason: 1}
    assert staged(box, view(1))["full_description"] is None
    assert jd_fetch.pending_reasons(stage_db(box))[view(1)] == "unrecorded"


def test_two_matching_postings_are_ambiguous(box):
    board = yaml.safe_load(yaml.safe_dump(FIX["greenhouse_board"]))
    board["jobs"][1]["location"] = {"name": "San Francisco, California, United States"}
    put(box, view(1))
    report = backfill(box, Boards({("GET", GREENHOUSE.format("examplelabs")): (200, board)}))
    assert report["filled"] == 0 and report["by_reason"] == {"ambiguous": 1}


def test_a_company_with_no_board_is_remembered_and_not_asked_again(box):
    put(box, view(1), company="Nowhere Robotics, Inc.")
    boards = Boards()
    first = backfill(box, boards)
    tried = sorted(boards.requests)
    assert tried == sorted(
        ("GET", url.format(slug))
        for url in (GREENHOUSE, ASHBY, LEVER)
        for slug in ("nowhererobotics", "nowhere-robotics")
    )
    assert first["boards"]["missing"] == 1 and first["by_reason"] == {"no_board": 1}
    boards.requests.clear()
    second = backfill(box, boards)
    assert boards.requests == [] and second["boards"]["cached_missing"] == 1
    later = date.today() + timedelta(days=box.settings.discovery.jd_backfill.miss_retry_days + 1)
    put(box, view(2), company="Nowhere Robotics", when=at(later))
    backfill(box, boards, today=later)
    assert len(boards.requests) == 6


def test_a_found_board_is_remembered(box):
    put(box, view(1), company="SampleCorp", title="Backend/AI Engineer")
    boards = Boards({("GET", ASHBY.format("samplecorp")): (200, FIX["ashby_board"])})
    assert backfill(box, boards)["filled"] == 1  # "Backend/AI" and "Backend / AI" are the same title
    put(box, view(2), company="SampleCorp", title="Backend/AI Engineer")
    boards.requests.clear()
    assert backfill(box, boards)["filled"] == 1
    assert boards.requests == [("GET", ASHBY.format("samplecorp"))]  # no more guessing


def test_configured_boards_are_used_without_guessing(box):
    (box.data_dir / "jd_boards.yaml").write_text(
        yaml.safe_dump({"companies": {"Demo Works LLC": {"provider": "lever", "board": "demoworks"}}}),
        encoding="utf-8",
    )
    put(box, view(1), company="Demo Works", title="Applied Scientist", location="United States (Remote)")
    boards = Boards({("GET", LEVER.format("demoworks")): (200, FIX["lever_board"])})
    assert backfill(box, boards)["filled"] == 1
    assert boards.requests == [("GET", LEVER.format("demoworks"))]
    assert jd_fetch.official_sources(stage_db(box))[view(1)].startswith("https://jobs.lever.co/demoworks/")


def test_boards_already_configured_elsewhere_are_reused(box):
    (box.data_dir / box.settings.discovery.boards_file).write_text(
        yaml.safe_dump({"boards": [{"provider": "greenhouse", "board": "exlabs", "company": "Example Labs"}]}),
        encoding="utf-8",
    )
    put(box, view(1))
    boards = Boards(greenhouse_board("exlabs"))
    assert backfill(box, boards)["filled"] == 1
    assert boards.requests == [("GET", GREENHOUSE.format("exlabs"))]


def test_workday_employers_are_searched_by_title_and_only_the_match_is_read(box):
    base = "https://synth.wd1.myworkdayjobs.com"
    (box.data_dir / "employers.yaml").write_text(
        yaml.safe_dump(
            {"employers": {"synth": {"name": "Synth Systems", "tenant": "synth", "site_id": "Ext", "base_url": base}}}
        ),
        encoding="utf-8",
    )
    put(box, view(1), company="Synth Systems", title="Software Engineer II", location="San Jose, CA, USA")
    api = f"{base}/wday/cxs/synth/Ext"
    path = "/job/San-Jose/Software-Engineer-II_R1001"
    boards = Boards(
        {
            ("POST", f"{api}/jobs"): (200, FIX["workday_search"]),
            ("GET", f"{api}{path}"): (200, FIX["workday_detail"]),
        }
    )
    assert backfill(box, boards)["filled"] == 1
    assert boards.requests == [("POST", f"{api}/jobs"), ("GET", f"{api}{path}")]
    assert jd_fetch.official_sources(stage_db(box))[view(1)] == f"{base}/Ext{path}"
    assert staged(box, view(1))["full_description"].startswith("SYNTHETIC official posting")


def test_a_rate_limited_host_is_not_asked_again_this_run_and_nothing_is_cached(box):
    put(box, view(1), company="Alpha Co")
    put(box, view(2), company="Beta Co")
    boards = Boards({("GET", GREENHOUSE.format(slug)): (429, {}) for slug in ("alpha", "beta")})
    report = backfill(box, boards)
    greenhouse = [url for _, url in boards.requests if "greenhouse" in url]
    assert greenhouse == [GREENHOUSE.format("alpha")]
    assert report["stopped"] == ["boards-api.greenhouse.io"]
    boards.requests.clear()
    backfill(box, boards)
    assert any("greenhouse" in url for _, url in boards.requests)  # the 429 was not remembered as "no board"


def test_requests_stop_at_the_cap_and_the_rest_wait(tmp_path):
    box = make_box(tmp_path, quick(max_requests=3))
    for n in range(3):
        put(box, view(n), company=f"Company {n}")
    boards = Boards()
    report = backfill(box, boards)
    assert len(boards.requests) == 3 and report["requests"] == 3
    assert report["stopped"] == ["max_requests"]
    assert report["still_pending"] == 3


def test_requests_are_spaced(tmp_path):
    box = make_box(tmp_path, quick(request_delay_seconds=1))
    put(box, view(1), company="Nowhere")
    waits = []
    backfill(box, Boards(), sleep=waits.append)
    assert len(waits) == 2 and all(w >= 1 for w in waits)  # three providers, one slug


def test_old_or_companyless_pending_jobs_are_left_alone(box):
    old = (datetime.now(UTC) - timedelta(days=box.settings.discovery.jd_backfill.max_age_days + 1)).isoformat()
    put(box, view(1), when=old)
    put(box, view(2), company=None)
    boards = Boards(greenhouse_board())
    report = backfill(box, boards)
    assert boards.requests == [] and report["filled"] == 0
    assert report["by_reason"] == {"no_company": 1}


def test_backfill_runs_on_its_own_and_status_imports_it(tmp_path):
    boards = Boards(greenhouse_board())
    box = make_box(tmp_path, client=boards.client())
    put(box, view(1))
    bridge.sync(box.store, box.data_dir, box.settings)
    assert not box.store.fetched_on(date.today().isoformat())
    result = box.backfill_job_texts(wait=True)
    assert not box.store.fetched_on(date.today().isoformat())
    assert result["status"] == "done"
    assert result["sources"]["jd_backfill"]["filled"] == 1
    assert job_at(box, view(1)).attributes["jd_status"] == "official"


def test_discovery_backfills_before_enrichment(tmp_path, monkeypatch):
    boards = Boards(greenhouse_board())
    box = make_box(tmp_path, client=boards.client())
    monkeypatch.setattr(ap_jobspy, "scrape_jobs", FakeLinkedInSearch([{"id": 1}], {"1": Page(429)}))
    read = []
    monkeypatch.setattr(
        ap_detail,
        "scrape_site_batch",
        lambda conn, site, jobs, delay=2.0, max_jobs=None: read.extend(jobs) or {"processed": 0},
    )
    result = discover(box, enrich=True)
    assert list(result["sources"]) == ["jobspy", "jd_backfill", "enrich"]
    assert result["sources"]["jd_backfill"]["filled"] == 1
    assert job_at(box, view(1)).attributes["jd_status"] == "official"


def test_backfill_tool_is_preparation_available_to_scheduled_runs():
    assert TOOL_TIERS["backfill_job_texts"] == "prepare" and "backfill_job_texts" in SCHEDULED_TOOLS


# Matching rules


@pytest.mark.parametrize(
    ("a", "b", "same"),
    [
        ("Software Engineer, Backend", "Software Engineer - Backend", True),
        ("Trust & Safety Engineer", "Trust and Safety Engineer", True),
        ("machine learning engineer", "Machine Learning Engineer", True),
        ("C++ Engineer", "C# Engineer", False),
        ("Software Engineer II", "Software Engineer", False),
        ("Senior ML Engineer", "ML Engineer", False),
    ],
)
def test_titles_match_only_when_equal_after_normalizing(a, b, same):
    assert jd_fetch.same_title(a, b) is same


@pytest.mark.parametrize(
    ("linkedin", "official", "fits"),
    [
        ("San Francisco, CA, USA", "San Francisco, CA", True),
        ("San Francisco, CA, USA", "San Francisco, California, United States", True),
        ("San Francisco, CA, USA", "Hybrid - San Francisco", True),
        ("San Francisco, CA, USA", "Seattle, WA; San Francisco, CA", True),
        ("San Francisco, CA, USA", "New York, NY", False),
        ("United States", "Remote - United States", True),
        ("United States (Remote)", "Remote", True),
        ("United States", "San Francisco, CA", False),
        ("Portland, OR, USA", "Portland, ME, USA", False),
        ("Paris, France", "Paris, TX, USA", False),
        ("San Francisco Bay Area", "San Francisco, CA", True),
        ("New York City Metropolitan Area", "New York, NY", True),
        ("San Francisco, CA, USA", "", False),
        ("", "San Francisco, CA", False),
    ],
)
def test_places_fit_by_the_pretag_location_reading(linkedin, official, fits):
    assert jd_fetch.places_fit(linkedin, official) is fits


# 4. daily report


def at(day: date) -> str:
    """Local noon of `day`, stored the way ApplyPilot stores discovery times (with an offset)."""
    return datetime(day.year, day.month, day.day, 12).astimezone().isoformat()


def test_coverage_counts_each_source_and_warns_when_linkedin_has_no_jd(box):
    today = date(2026, 11, 23)
    text = "SYNTHETIC text. " * 20
    for back in range(1, 4):  # three earlier days: LinkedIn 9 of 10 with text
        day = today - timedelta(days=back)
        for n in range(10):
            put(box, view(f"{back}{n}"), text=text if n < 9 else None, when=at(day))
    for n in range(6):  # today: LinkedIn all pending
        put(box, view(f"t{n}"), when=at(today))
    for n in range(5):
        put(box, f"https://www.indeed.com/viewjob?jk=t{n}", site="indeed", text=text, when=at(today))
    report = jd_fetch.coverage(stage_db(box), box.settings, today.isoformat())
    assert report["sources"]["linkedin"] == {"new": 6, "with_jd": 0, "official": 0, "pending": 6, "none": 0}
    assert report["sources"]["indeed"] == {"new": 5, "with_jd": 5, "official": 0, "pending": 0, "none": 0}
    (warning,) = report["warnings"]
    assert warning["source"] == "linkedin" and warning["kind"] == "zero"
    assert warning["ratio"] == 0 and warning["recent_ratio"] == 0.9


def test_coverage_warns_on_a_sharp_drop_and_on_a_source_gone_quiet(box):
    today = date(2026, 11, 23)
    text = "SYNTHETIC text. " * 20
    for back in range(1, 4):
        day = today - timedelta(days=back)
        for n in range(10):
            put(box, view(f"{back}{n}"), text=text, when=at(day))
            put(box, f"https://www.indeed.com/viewjob?jk={back}{n}", site="indeed", text=text, when=at(day))
    for n in range(10):
        put(box, view(f"t{n}"), text=text if n < 3 else None, when=at(today))
    warnings = {w["source"]: w for w in jd_fetch.coverage(stage_db(box), box.settings, today.isoformat())["warnings"]}
    assert warnings["linkedin"]["kind"] == "drop" and warnings["linkedin"]["ratio"] == 0.3
    assert warnings["indeed"]["kind"] == "no_new"


def test_officially_filled_jd_does_not_hide_a_broken_source(box):
    put(box, view(1))
    backfill(box, Boards(greenhouse_board()))
    for n in range(2, 6):
        put(box, view(n), company=None)
    report = jd_fetch.coverage(stage_db(box), box.settings, date.today().isoformat())
    assert report["sources"]["linkedin"] == {"new": 5, "with_jd": 0, "official": 1, "pending": 4, "none": 0}
    assert report["warnings"][0]["kind"] == "zero"


def test_small_days_warn_on_wholly_missing_text(box):
    today = date(2026, 11, 23)
    for n in range(4):
        put(box, view(f"t{n}"), when=at(today))
    assert jd_fetch.coverage(stage_db(box), box.settings, today.isoformat())["warnings"][0]["kind"] == "zero"


def test_fetch_status_and_discovery_status_carry_the_day_coverage(box, monkeypatch):
    monkeypatch.setattr(ap_jobspy, "scrape_jobs", FakeLinkedInSearch([{"id": 1}], {"1": Page(429)}))
    result = discover(box, backfill=False)
    today = date.today().isoformat()
    assert result["jd_coverage"]["day"] == today
    assert result["jd_coverage"]["sources"]["linkedin"]["pending"] == 1
    assert box.get_fetch_status()["jd_coverage"]["sources"]["linkedin"]["pending"] == 1


def test_fetch_status_without_any_discovery_has_empty_coverage(box):
    assert box.get_fetch_status()["jd_coverage"] == {"day": date.today().isoformat(), "sources": {}, "warnings": []}


def test_the_ranking_marks_jd_pending_postings(box):
    put(box, view(1))
    bridge.sync(box.store, box.data_dir, box.settings)
    job = job_at(box, view(1))
    box.submit_job_tags(job.id, ["role.ml_engineering", "location.us.seattle"])
    result = box.build_apply_list(limit=0)
    html = Path(result["files"]["html"]).read_text(encoding="utf-8")
    assert "JD 待补" in html


def redirect(location):
    response = Response()
    response.status_code = 302
    response.headers["Location"] = location
    response._content = b""
    return response


def test_normal_page_with_captcha_mentions_is_parsed(box):
    html = (
        FIX["linkedin_page"]
        .replace("Build ranking", "CAPTCHA: Build ranking")
        .replace("</head>", "<script src='/recaptcha.js'></script></head>")
    )
    li = scraper({"1": Page(200, html), "2": ok()})
    with jd_fetch.paced_linkedin(stage_db(box), box.settings) as gate:
        assert "CAPTCHA" in li._fetch_details("1")["description"]
        assert li._fetch_details("2")["description"]
    assert gate.blocked is None


def test_job_redirect_is_followed_once_and_paced(box):
    target = "https://uk.linkedin.com/jobs/view/canonical"
    li = scraper({"1": redirect(target), "canonical": ok()})
    waits = []
    with jd_fetch.paced_linkedin(stage_db(box), box.settings, sleep=waits.append) as gate:
        assert li._fetch_details("1")["description"]
    assert li.session.requested == [view(1), target]
    assert len(waits) == 1 and gate.report()["requested"] == 2


@pytest.mark.parametrize(("target", "reason"), [("/authwall?x=1", "authwall"), ("/checkpoint/", "captcha")])
def test_wall_redirect_stops_before_following_location(box, target, reason):
    li = scraper({"1": redirect(target), "2": ok()})
    with jd_fetch.paced_linkedin(stage_db(box), box.settings) as gate:
        assert li._fetch_details("1") == li._fetch_details("2") == {}
    assert li.session.requested == [view(1)]
    assert gate.blocked == {"request": 1, "reason": reason}


@pytest.mark.parametrize("target", ["/jobs/view/third", "https://linkedin.com.example.org/jobs/view/third"])
def test_redirect_chain_stops_after_one_hop(box, target):
    li = scraper({"1": redirect("/jobs/view/second"), "second": redirect(target)})
    with jd_fetch.paced_linkedin(stage_db(box), box.settings):
        assert li._fetch_details("1") == {}
    assert li.session.requested == [view(1), view("second")]
    assert jd_fetch.pending_reasons(stage_db(box))[view(1)] == "redirect"


@pytest.mark.parametrize("expires", [False, True])
def test_empty_or_expired_positive_cache_checks_other_boards(box, expires):
    company = "SampleCorp"
    put(box, view(1), company=company, title="Backend/AI Engineer")
    gh = ("GET", GREENHOUSE.format("samplecorp"))
    ashby = ("GET", ASHBY.format("samplecorp"))
    boards = Boards({gh: (200, {"jobs": []}), ashby: (200, FIX["ashby_board"])})
    assert backfill(box, boards)["filled"] == 1
    boards.routes[gh] = (200, FIX["greenhouse_board"])
    if not expires:
        boards.routes[ashby] = (200, {"jobs": []})
    later = date.today() + timedelta(days=30 if expires else 1)
    put(box, view(2), company=company, when=at(later))
    boards.requests.clear()
    assert backfill(box, boards, today=later)["filled"] == 1
    assert boards.requests == ([gh] if expires else [ashby, gh])
