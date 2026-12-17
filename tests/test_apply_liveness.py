"""The check before an apply step opens a browser for a job (specs/apply-liveness.md). All pages, boards and jobs here
are SYNTHETIC and served offline via httpx.MockTransport; nothing reaches a real site."""

import httpx
import pytest

from intent_job_agent import liveness
from intent_job_agent.discovery import fetch_board
from intent_job_agent.domain import Job
from intent_job_agent.store import Store

from .conftest import settings
from .test_discovery import greenhouse_job
from .test_slice6 import DAY, FakeRunner, add_jobs, box, write_applicant, write_letters  # noqa: F401 - box fixture

OPEN_PAGE = "<html><body><h1>ML Engineer</h1><button>Apply now</button></body></html>"


class Sites:
    """SYNTHETIC sites: `pages` maps a URL to a response or a callable; anything else answers 200 OPEN_PAGE."""

    def __init__(self, pages=None):
        self.pages = pages or {}
        self.requests: list[str] = []
        self.cookies: list[str | None] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(str(request.url))
        self.cookies.append(request.headers.get("cookie"))
        answer = self.pages.get(str(request.url))
        if callable(answer):
            return answer(request)
        return answer or httpx.Response(200, text=OPEN_PAGE, headers={"content-type": "text/html"})

    def factory(self):
        return httpx.Client(transport=httpx.MockTransport(self.handler))


def checker(sites: Sites, **kwargs) -> liveness.Checker:
    return liveness.Checker(settings().apply.liveness, client_factory=sites.factory, sleep=lambda _: None, **kwargs)


def job(url: str, source: str = "jobspy", board: str = "", **attributes) -> Job:
    return Job(id="job-1", source=source, board=board, url=url, title="ML Engineer", attributes=attributes, tags=[])


@pytest.fixture
def store(tmp_path):
    return Store(tmp_path / "agent.sqlite", settings())


def html(text: str, status: int = 200) -> httpx.Response:
    return httpx.Response(status, text=text, headers={"content-type": "text/html; charset=utf-8"})


# --- pages --------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("status", [404, 410])
def test_a_page_that_is_gone_is_closed(store, status):
    sites = Sites({"https://careers.example.test/jobs/7": html("Not here", status)})
    verdict = checker(sites)(job("https://careers.example.test/jobs/7"), store)
    assert verdict == liveness.Verdict("closed", f"http_{status}")


def test_a_redirect_to_an_error_address_is_closed(store):
    start, board = "https://boards.example.test/acme/jobs/42", "https://boards.example.test/acme?error=true"
    sites = Sites({start: httpx.Response(302, headers={"location": board}), board: html(OPEN_PAGE)})
    assert checker(sites)(job(start), store) == liveness.Verdict("closed", "redirect_error")


def test_a_redirect_back_to_the_careers_page_is_closed(store):
    start, home = "https://www.example.test/careers/jobs/42", "https://www.example.test/careers"
    sites = Sites({start: httpx.Response(301, headers={"location": home}), home: html(OPEN_PAGE)})
    assert checker(sites)(job(start), store) == liveness.Verdict("closed", "redirect_parent")


def test_a_redirect_to_the_same_posting_elsewhere_says_nothing(store):
    start, moved = "https://apply.example.test/j/42", "https://apply.example.test/acme/j/42"
    sites = Sites({start: httpx.Response(301, headers={"location": moved}), moved: html(OPEN_PAGE)})
    assert checker(sites)(job(start), store) == liveness.Verdict("unknown", "no_signal")


def test_a_page_that_says_it_is_closed_is_closed(store):
    page = html("<main><p>Sorry, this position is NO LONGER\n accepting applications.</p></main>")
    sites = Sites({"https://jobs.example.test/42": page})
    assert checker(sites)(job("https://jobs.example.test/42"), store) == liveness.Verdict("closed", "phrase")


def test_an_open_posting_that_mentions_filling_the_position_is_not_closed(store):
    page = html("<p>Applications are accepted until the position has been filled.</p><button>Apply</button>")
    sites = Sites({"https://jobs.example.test/42": page})
    assert checker(sites)(job("https://jobs.example.test/42"), store).state == "unknown"


def test_words_only_in_scripts_say_nothing(store):
    page = html('<html><script>var t={"gone":"This job is no longer accepting applications"}</script><p>Apply</p>')
    sites = Sites({"https://jobs.example.test/42": page})
    assert checker(sites)(job("https://jobs.example.test/42"), store) == liveness.Verdict("unknown", "no_signal")


@pytest.mark.parametrize("error", [httpx.ConnectError("down"), httpx.ReadTimeout("slow")])
def test_a_network_failure_says_nothing(store, error):
    def fail(request):
        raise error

    sites = Sites({"https://jobs.example.test/42": fail})
    assert checker(sites)(job("https://jobs.example.test/42"), store) == liveness.Verdict("unknown", "network_error")


def test_other_statuses_say_nothing(store):
    sites = Sites({"https://jobs.example.test/42": html("Blocked", 403)})
    assert checker(sites)(job("https://jobs.example.test/42"), store) == liveness.Verdict("unknown", "http_403")


def test_linkedin_and_indeed_are_never_requested(store):
    sites = Sites()
    check = checker(sites)
    for url in ("https://www.linkedin.com/jobs/view/123", "https://www.indeed.com/viewjob?jk=abc"):
        assert check(job(url), store) == liveness.Verdict("unknown", "skipped_host")
    assert sites.requests == []


def test_the_employer_site_behind_a_linkedin_listing_is_checked(store):
    employer = "https://careers.example.test/jobs/7"
    sites = Sites({employer: html("Gone", 404)})
    listing = job("https://www.linkedin.com/jobs/view/123", application_url=employer)
    assert checker(sites)(listing, store) == liveness.Verdict("closed", "http_404")
    assert sites.requests == [employer]


def test_no_cookie_carries_over_between_jobs(store):
    first, second = "https://a.example.test/jobs/1", "https://a.example.test/jobs/2"
    sites = Sites({first: httpx.Response(200, text=OPEN_PAGE, headers={"set-cookie": "s=1; Path=/"})})
    check = checker(sites)
    check(job(first), store)
    check(job(second), store)
    assert sites.cookies == [None, None]


def test_requests_are_spaced(store):
    waits, now = [], [100.0]
    sites = Sites()
    check = liveness.Checker(
        settings().apply.liveness, client_factory=sites.factory, sleep=waits.append, clock=lambda: now[0]
    )
    check(job("https://a.example.test/jobs/1"), store)
    now[0] += 0.5
    check(job("https://b.example.test/jobs/2"), store)
    assert waits == [pytest.approx(settings().apply.liveness.request_delay_seconds - 0.5)]


def test_a_local_only_workspace_requests_nothing(store):
    sites = Sites()
    verdict = checker(sites, execution_mode="local_only")(job("https://a.example.test/jobs/1"), store)
    assert verdict.state == "unknown" and sites.requests == []


# --- Workday ------------------------------------------------------------------------------------------------------


WORKDAY = "https://acme.wd5.myworkdayjobs.com/en-US/Acme_Careers/job/Austin-TX/ML-Engineer_R123"
WORKDAY_API = "https://acme.wd5.myworkdayjobs.com/wday/cxs/acme/Acme_Careers/job/Austin-TX/ML-Engineer_R123"


@pytest.mark.parametrize(
    ("answer", "expected"),
    [
        (httpx.Response(404, json={"httpStatus": 404}), liveness.Verdict("closed", "workday_404")),
        (
            httpx.Response(200, json={"jobPostingInfo": {"title": "ML Engineer"}}),
            liveness.Verdict("open", "workday_200"),
        ),
        (httpx.Response(403, json={"httpStatus": 403}), liveness.Verdict("unknown", "workday_403")),
    ],
)
def test_workday_postings_are_read_from_its_own_api(store, answer, expected):
    sites = Sites({WORKDAY_API: answer})
    assert checker(sites)(job(WORKDAY + "/apply", source="workday", board="Acme"), store) == expected
    assert sites.requests == [WORKDAY_API]


def test_workday_site_addresses_too(store):
    page = "https://wd1.myworkdaysite.com/recruiting/acme/External/job/Remote/Data-Scientist_JR9"
    api = "https://wd1.myworkdaysite.com/wday/cxs/acme/External/job/Remote/Data-Scientist_JR9"
    sites = Sites({api: httpx.Response(404)})
    assert checker(sites)(job(page), store) == liveness.Verdict("closed", "workday_404")


# --- boards -------------------------------------------------------------------------------------------------------


def board_jobs(*numbers) -> list[Job]:
    """The SYNTHETIC board's postings as discovery stores them (same stable ids)."""
    payload = {"jobs": [greenhouse_job(n) for n in numbers], "meta": {"total": len(numbers)}}
    client = httpx.Client(transport=httpx.MockTransport(lambda request: httpx.Response(200, json=payload)))
    return fetch_board("greenhouse", "acme", company="Acme", timeout_seconds=5, client=client)


LIST_API = "https://boards-api.greenhouse.io/v1/boards/acme/jobs?content=true"


def board(*numbers, status=200) -> httpx.Response:
    return httpx.Response(status, json={"jobs": [greenhouse_job(n) for n in numbers], "meta": {"total": len(numbers)}})


def test_a_board_job_is_looked_up_in_the_live_list_once_per_board(store):
    first, second = board_jobs(1, 2)
    sites = Sites({LIST_API: board(2)})
    check = checker(sites)
    assert check(first, store) == liveness.Verdict("closed", "board_list")
    assert check(second, store) == liveness.Verdict("open", "board_list")
    assert sites.requests == [LIST_API]


def test_without_the_live_list_a_newer_snapshot_without_the_job_closes_it(store):
    first, second = board_jobs(1, 2)
    store.record_board_snapshot("greenhouse", "acme", [first.id, second.id])
    store.record_board_snapshot("greenhouse", "acme", [second.id])
    sites = Sites({LIST_API: board(status=500)})
    check = checker(sites)
    assert check(first, store) == liveness.Verdict("closed", "board_snapshot")
    assert check(second, store).state == "unknown"


def test_a_job_never_in_a_snapshot_is_not_closed_by_one(store):
    (first,) = board_jobs(1)
    store.record_board_snapshot("greenhouse", "acme", ["someone-else"])
    sites = Sites({LIST_API: board(status=500)})
    assert checker(sites)(first, store).state == "unknown"


def test_avature_jobs_use_the_snapshot_without_a_request(store):
    gone = Job(id="av-1", source="avature", board="acme", url="https://acme.avature.example/jobs/1", tags=[])
    store.record_board_snapshot("avature", "acme", [gone.id])
    store.record_board_snapshot("avature", "acme", [])
    sites = Sites()
    assert checker(sites)(gone, store) == liveness.Verdict("closed", "board_snapshot")
    assert sites.requests == []


# --- the apply step -----------------------------------------------------------------------------------------------


def test_a_closed_job_is_recorded_as_expired_without_a_browser(box):  # noqa: F811 - the fixture
    write_applicant(box.data_dir)
    jobs = add_jobs(box, ["Co0", "Co1", "Co2"])
    write_letters(box, jobs)
    sites = Sites({"https://jobs.example.test/j01": html("Gone", 404)})
    box.liveness_check = checker(sites)
    box.apply_runner = FakeRunner()
    batch = box.prepare_apply_batch(DAY)
    box.start_applying(batch["batch_id"], batch["summary"])

    assert [spec.job_id for spec in box.apply_runner.calls] == ["j00", "j02"]  # no agent, no browser for j01
    applications = box.store.applications()
    assert applications["j01"]["status"] == "failed"
    assert applications["j01"]["note"].startswith("expired; ") and "http_404" in applications["j01"]["note"]
    (attempt,) = [a for a in box.store.apply_attempts() if a["job_id"] == "j01"]
    assert attempt["status"] == "failed" and attempt["reason"] == "expired" and attempt["run_id"] is None
    by_id = {item["job_id"]: item for item in box.apply_status()["jobs"]}
    assert by_id["j01"]["result"] == "failed" and by_id["j01"]["reason"] == "expired"
    assert applications["j00"]["status"] == applications["j02"]["status"] == "waiting"


def test_a_check_that_cannot_tell_lets_the_job_run(box):  # noqa: F811 - the fixture
    write_applicant(box.data_dir)
    jobs = add_jobs(box, ["Co0"])
    write_letters(box, jobs)

    def broken(job, store):
        raise RuntimeError("synthetic failure inside the check")

    box.liveness_check = broken
    box.apply_runner = FakeRunner()
    batch = box.prepare_apply_batch(DAY)
    box.start_applying(batch["batch_id"], batch["summary"])
    assert [spec.job_id for spec in box.apply_runner.calls] == ["j00"]
    assert box.store.applications()["j00"]["status"] == "waiting"


def test_the_check_can_be_turned_off(box):  # noqa: F811 - the fixture
    off = box.settings.apply.liveness.model_copy(update={"enabled": False})
    sites = Sites({"https://jobs.example.test/42": html("Gone", 404)})
    check = liveness.Checker(off, client_factory=sites.factory, sleep=lambda _: None)
    assert check(job("https://jobs.example.test/42"), box.store) == liveness.Verdict("unknown", "disabled")
    assert sites.requests == []
