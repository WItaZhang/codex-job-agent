"""Public ATS boards. All responses here are SYNTHETIC and served offline via httpx.MockTransport."""

import json
import sqlite3

import httpx
import pytest

from intent_job_agent.domain import InvariantError, Salary
from intent_job_agent.jobs.discovery import DiscoveryError, fetch_board
from intent_job_agent.network_dreaming import Journal
from intent_job_agent.store import Store
from intent_job_agent.tools import SCHEDULED_TOOLS
from tests.jobs.boards import DAY1, FakeBoards, ashby_job, greenhouse_job, lever_job, write_boards
from tests.jobs.boards import box as box
from tests.jobs.boards import fake as fake
from tests.support import settings

# Parsing (ported from main)


def test_greenhouse_jobs_are_parsed_into_untagged_jobs():
    fake = FakeBoards()
    fake.greenhouse["acme"] = [greenhouse_job(1)]
    (job,) = fetch_board("greenhouse", "acme", company="Acme", timeout_seconds=5, client=fake.client())
    assert (job.title, job.company, job.source, job.board) == (
        "Machine Learning Engineer",
        "Acme",
        "greenhouse",
        "acme",
    )
    assert job.url == "https://boards.greenhouse.io/acme/jobs/1"
    assert job.location == "San Francisco, CA"
    assert job.description == "SYNTHETIC: build & ship models"
    assert job.tags == []
    assert job.attributes["department"] == "Engineering"


def test_lever_pages_through_and_reads_salary():
    fake = FakeBoards()
    fake.lever["beta"] = [lever_job(n) for n in range(103)]
    jobs = fetch_board("lever", "beta", company="Beta", timeout_seconds=5, client=fake.client())
    assert len(jobs) == 103 and len({job.id for job in jobs}) == 103
    assert jobs[0].salary == Salary(currency="USD", period="year", min=150000, max=200000)


def test_ashby_excludes_unlisted_jobs_and_reads_salary():
    fake = FakeBoards()
    fake.ashby["gamma"] = [ashby_job(1), ashby_job(2, listed=False)]
    (job,) = fetch_board("ashby", "gamma", company="Gamma", timeout_seconds=5, client=fake.client())
    assert job.salary == Salary(currency="USD", period="year", min=180000, max=240000)
    assert job.location == "Remote - US"


def test_a_failed_fetch_is_an_error_not_an_empty_board():
    fake = FakeBoards()
    fake.failing.add("acme")
    with pytest.raises(DiscoveryError):
        fetch_board("greenhouse", "acme", company="Acme", timeout_seconds=5, client=fake.client())


def test_a_repeated_full_page_cannot_turn_into_a_partial_success():
    offsets = []

    def repeated_page(request):
        offsets.append(int(request.url.params["skip"]))
        assert len(offsets) <= 2
        return httpx.Response(200, json=[lever_job(i) for i in range(int(request.url.params["limit"]))])

    with httpx.Client(transport=httpx.MockTransport(repeated_page)) as client:
        with pytest.raises(DiscoveryError, match="pagination made no progress"):
            fetch_board("lever", "beta", company="Beta", timeout_seconds=5, client=client)
        assert not client.is_closed
    assert offsets == [0, 100]


def test_a_conflicting_duplicate_fails_the_whole_board_with_its_index():
    fake = FakeBoards()
    fake.greenhouse["acme"] = [greenhouse_job(1), greenhouse_job(1, "Different title")]
    with pytest.raises(DiscoveryError, match="batch index 1: Conflicting duplicate posting"):
        fetch_board("greenhouse", "acme", company="Acme", timeout_seconds=5, client=fake.client())


@pytest.mark.parametrize("board", ["https://evil.example/x", "../x", ""])
def test_board_must_be_a_token(board):
    with pytest.raises(DiscoveryError):
        fetch_board("greenhouse", board, company="X", timeout_seconds=5, client=FakeBoards().client())


def test_job_ids_are_stable_across_fetches():
    fake = FakeBoards()
    fake.greenhouse["acme"] = [greenhouse_job(1)]
    first = fetch_board("greenhouse", "acme", company="Acme", timeout_seconds=5, client=fake.client())
    second = fetch_board("greenhouse", "acme", company="Acme", timeout_seconds=5, client=fake.client())
    assert first[0].id == second[0].id


# Tools


def test_board_tools_are_available_to_scheduled_runs():
    assert {"check_board", "fetch_boards"} <= SCHEDULED_TOOLS


@pytest.mark.parametrize("launch,status", [("discover_jobs", "discovery_status"), ("fetch_boards", "boards_status")])
@pytest.mark.parametrize("wait", [True, False])
def test_a_startup_error_leaves_no_phantom_running_fetch(box, monkeypatch, launch, status, wait):
    write_boards(box, [{"provider": "greenhouse", "board": "synthetic"}])

    def unavailable(*args, **kwargs):
        raise OSError("synthetic journal unavailable")

    monkeypatch.setattr(Journal, "start", unavailable)
    for _ in range(2):  # a retry reaches initialization again instead of being rejected as concurrent
        with pytest.raises(OSError, match="journal unavailable"):
            getattr(box, launch)(wait=wait)
        assert getattr(box, status)()["status"] == "failed"


def test_check_board_previews_without_storing(box, fake):
    fake.greenhouse["acme"] = [greenhouse_job(n) for n in range(5)]
    preview = box.check_board("greenhouse", "acme")
    assert preview["count"] == 5 and len(preview["sample_titles"]) <= 5
    assert box.store.jobs() == []


def test_fetch_boards_stores_new_untagged_jobs_and_reports_each_board(box, fake):
    fake.greenhouse["acme"] = [greenhouse_job(1), greenhouse_job(2)]
    fake.lever["beta"] = [lever_job(1)]
    fake.failing.add("broken")
    write_boards(
        box,
        [
            {"provider": "greenhouse", "board": "acme", "company": "Acme"},
            {"provider": "lever", "board": "beta", "company": "Beta"},
            {"provider": "ashby", "board": "broken", "company": "Broken"},
        ],
    )
    result = {(b["provider"], b["board"]): b for b in box.fetch_boards(wait=True)["boards"]}
    assert result[("greenhouse", "acme")]["new"] == 2
    assert result[("lever", "beta")]["new"] == 1
    assert result[("ashby", "broken")]["error"]
    assert len(box.list_untagged_jobs()["jobs"]) == 3
    again = {(b["provider"], b["board"]): b for b in box.fetch_boards(wait=True)["boards"]}
    assert again[("greenhouse", "acme")]["new"] == 0  # no duplicates
    assert len(box.store.jobs()) == 3


def test_title_include_filters_before_storing(box, fake):
    fake.greenhouse["acme"] = [
        greenhouse_job(1, "Machine Learning Engineer"),
        greenhouse_job(2, "Account Executive"),
        greenhouse_job(3, "Research Scientist"),
    ]
    write_boards(
        box,
        [{"provider": "greenhouse", "board": "acme", "company": "Acme", "title_include": ["engineer", "scientist"]}],
    )
    (report,) = box.fetch_boards(wait=True)["boards"]
    assert (report["new"], report["filtered_out"]) == (2, 1)
    assert sorted(j["title"] for j in box.list_untagged_jobs()["jobs"]) == [
        "Machine Learning Engineer",
        "Research Scientist",
    ]


def _tag_all(box):
    for job in box.list_untagged_jobs(limit=100)["jobs"]:
        box.submit_job_tags(job["job_id"], ["role.ml_engineering", "specialty.ai_infra"])


def test_jobs_gone_from_their_board_are_not_recommended(box, fake):
    fake.greenhouse["acme"] = [greenhouse_job(1), greenhouse_job(2)]
    write_boards(box, [{"provider": "greenhouse", "board": "acme", "company": "Acme"}])
    box.fetch_boards(wait=True)
    _tag_all(box)
    gone = next(j.id for j in box.store.jobs() if j.url.endswith("/2"))
    fake.greenhouse["acme"] = [greenhouse_job(1)]
    box.fetch_boards(wait=True)
    assert gone not in {j["job_id"] for j in box.select_today(DAY1)["jobs"]}


def test_a_failed_refetch_keeps_jobs_open(box, fake):
    fake.greenhouse["acme"] = [greenhouse_job(1)]
    write_boards(box, [{"provider": "greenhouse", "board": "acme", "company": "Acme"}])
    box.fetch_boards(wait=True)
    _tag_all(box)
    fake.failing.add("acme")
    (report,) = box.fetch_boards(wait=True)["boards"]
    assert report["error"]
    assert len(box.select_today(DAY1)["jobs"]) == 1


def test_manually_imported_jobs_stay_open(box):
    (box.data_dir / "jobs.json").write_text(json.dumps([{"id": "m1", "title": "T", "description": "SYNTHETIC"}]))
    box.import_jobs(str(box.data_dir / "jobs.json"))
    box.submit_job_tags("m1", ["role.ml_engineering"])
    assert [j["job_id"] for j in box.select_today(DAY1)["jobs"]] == ["m1"]


def test_jobs_already_known_by_url_are_skipped_on_every_board(box, fake):
    """A posting whose URL a stored job already has is not stored again, whatever the source."""
    fake.greenhouse["acme"] = [greenhouse_job(1), greenhouse_job(2)]
    hand = {"id": "m1", "title": "T", "url": "https://boards.greenhouse.io/acme/jobs/1", "description": "SYNTHETIC"}
    (box.data_dir / "jobs.json").write_text(json.dumps([hand]))
    box.import_jobs(str(box.data_dir / "jobs.json"))
    write_boards(box, [{"provider": "greenhouse", "board": "acme", "company": "Acme"}])
    (report,) = box.fetch_boards(wait=True)["boards"]
    assert (report["already_known"], report["new"]) == (1, 1)
    assert len(box.store.jobs()) == 2


def test_untagged_jobs_are_listed_newest_first_in_configured_batches(box, fake):
    fake.greenhouse["acme"] = [greenhouse_job(n) for n in range(50)]
    write_boards(box, [{"provider": "greenhouse", "board": "acme", "company": "Acme"}])
    box.fetch_boards(wait=True)
    listed = box.list_untagged_jobs()["jobs"]
    assert len(listed) == box.settings.discovery.untagged_batch
    stored = [j.id for j in box.store.jobs()]
    assert [j["job_id"] for j in listed] == list(reversed(stored))[: len(listed)]


def test_boards_file_must_exist_in_the_data_dir(box):
    with pytest.raises(InvariantError):
        box.fetch_boards()


def test_database_from_the_previous_version_still_loads(tmp_path):
    """Upgrading must not lose the user's intent or jobs."""
    path = tmp_path / "agent.sqlite"
    s = settings()
    Store(path, s)
    old_job = {"id": "old", "title": "T", "company": "C", "url": "", "tags": [], "salary": None, "description": ""}
    with sqlite3.connect(path) as db:
        db.execute("INSERT INTO jobs (id, data) VALUES (?, ?)", ("old", json.dumps(old_job)))
    job = Store(path, s).job("old")
    assert (job.id, job.source, job.board, job.location, job.attributes) == ("old", "manual", "", "", {})


def test_title_include_matches_at_the_start_of_a_word():
    from intent_job_agent.domain import Job
    from intent_job_agent.jobs.boards import BoardSpec

    spec = BoardSpec(provider="greenhouse", board="acme", title_include=("AI", "engineer"))

    def keeps(title: str) -> bool:
        return spec.keeps(Job(id="j", title=title, tags=[]))

    assert not keeps("Senior Retail Associate") and not keeps("Maintenance Technician") and not keeps("Email Ops")
    assert keeps("Gen AI Engineer") and keeps("AI/ML Scientist") and keeps("Engineering Manager")
    assert keeps("(AI) Researcher")
