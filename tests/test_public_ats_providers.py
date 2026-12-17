"""SmartRecruiters and Workable public boards (specs/ats-registry.md §1).

Every payload is SYNTHETIC (tests/fixtures/ats_registry/) and served offline via httpx.MockTransport.
"""

import copy
import json
from pathlib import Path

import httpx
import pytest
import yaml

from intent_job_agent.boards import BoardSpec
from intent_job_agent.discovery import DiscoveryError, fetch_board, read_detail
from intent_job_agent.store import Store
from intent_job_agent.tools import Toolbox

from .conftest import BASE_INTENT, BASE_VOCAB, settings

FIXTURES = Path(__file__).parent / "fixtures" / "ats_registry"


def fixture(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def sr_posting(n: int, title: str = "Software Engineer") -> dict:
    posting = copy.deepcopy(fixture("smartrecruiters_postings.synthetic.json")["content"][0])
    return {**posting, "id": f"70000000{n:08d}", "name": title}


class FakeAts:
    """SYNTHETIC SmartRecruiters / Workable endpoints. `status` overrides a board's HTTP status."""

    def __init__(self):
        self.sr: dict[str, list[dict]] = {}
        self.sr_details: dict[str, dict | int] = {}
        self.workable: dict[str, dict] = {}
        self.status: dict[str, int] = {}
        self.requests: list[str] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(str(request.url))
        parts = request.url.path.strip("/").split("/")
        if request.url.host == "api.smartrecruiters.com":
            board = parts[2]
            if board in self.status:
                return httpx.Response(self.status[board])
            if len(parts) == 5:
                detail = self.sr_details.get(parts[4], fixture("smartrecruiters_detail.synthetic.json"))
                return httpx.Response(detail) if isinstance(detail, int) else httpx.Response(200, json=detail)
            offset, limit = int(request.url.params["offset"]), int(request.url.params["limit"])
            items = self.sr[board]
            page = {
                "offset": offset,
                "limit": limit,
                "totalFound": len(items),
                "content": items[offset : offset + limit],
            }
            return httpx.Response(200, json=page)
        if request.url.host == "apply.workable.com":
            board = parts[-1]
            if board in self.status:
                return httpx.Response(self.status[board])
            return httpx.Response(200, json=self.workable[board])
        return httpx.Response(404)

    def client(self) -> httpx.Client:
        return httpx.Client(transport=httpx.MockTransport(self.handler))


def fetch(fake, provider, board, company="SynthCo"):
    return fetch_board(provider, board, company=company, timeout_seconds=5, client=fake.client())


# --- SmartRecruiters ----------------------------------------------------------------------------


def test_smartrecruiters_postings_become_untagged_jobs_without_text():
    fake = FakeAts()
    fake.sr["synthco"] = fixture("smartrecruiters_postings.synthetic.json")["content"]
    ml, sales = fetch(fake, "smartrecruiters", "synthco")
    assert (ml.source, ml.board, ml.company, ml.title) == (
        "smartrecruiters",
        "synthco",
        "SynthCo",
        "Machine Learning Engineer",
    )
    assert ml.url == "https://jobs.smartrecruiters.com/synthco/7000000000000001"
    assert ml.location == "Austin, TX, United States"
    assert ml.description == "" and ml.tags == []
    assert ml.attributes["country"] == "US"
    assert ml.attributes["workplace_type"] == "hybrid"
    assert ml.attributes["employment_type"] == "Full-time"
    assert ml.attributes["experience_level"] == "Associate"
    assert ml.attributes["department"] == "Engineering"
    assert "department" not in sales.attributes  # an empty department object says nothing
    assert sales.location == "Sydney, NSW, au"  # no fullLocation: city, region and country
    assert (sales.attributes["country"], sales.attributes["workplace_type"]) == ("AU", "remote")


def test_smartrecruiters_pages_through_the_whole_board():
    fake = FakeAts()
    fake.sr["big"] = [sr_posting(n) for n in range(150)]
    jobs = fetch(fake, "smartrecruiters", "big")
    assert len(jobs) == 150 and len({job.id for job in jobs}) == 150
    assert len(fake.requests) == 2


def test_an_empty_smartrecruiters_board_is_one_request():
    fake = FakeAts()
    fake.sr["empty"] = []
    assert fetch(fake, "smartrecruiters", "empty") == []
    assert len(fake.requests) == 1


@pytest.mark.parametrize("status", [404, 500])
def test_a_failed_smartrecruiters_board_is_an_error_not_an_empty_board(status):
    fake = FakeAts()
    fake.status["synthco"] = status
    with pytest.raises(DiscoveryError):
        fetch(fake, "smartrecruiters", "synthco")


def test_a_smartrecruiters_response_without_content_is_an_error():
    def handler(request):
        return httpx.Response(200, json={"totalFound": 1})

    with pytest.raises(DiscoveryError):
        fetch_board(
            "smartrecruiters",
            "x",
            company="",
            timeout_seconds=5,
            client=httpx.Client(transport=httpx.MockTransport(handler)),
        )


def test_smartrecruiters_detail_supplies_the_text():
    fake = FakeAts()
    fake.sr["synthco"] = fixture("smartrecruiters_postings.synthetic.json")["content"]
    job = fetch(fake, "smartrecruiters", "synthco")[0]
    read = read_detail(job, timeout_seconds=5, client=fake.client())
    assert fake.requests[-1] == "https://api.smartrecruiters.com/v1/companies/synthco/postings/7000000000000001"
    assert read.description == ("SYNTHETIC: SynthCo builds things.\nSYNTHETIC: train & ship models.\nSYNTHETIC: Python")
    assert read.model_copy(update={"description": ""}) == job


def test_a_failed_smartrecruiters_detail_is_an_error():
    fake = FakeAts()
    fake.sr["synthco"] = fixture("smartrecruiters_postings.synthetic.json")["content"]
    job = fetch(fake, "smartrecruiters", "synthco")[0]
    fake.sr_details["7000000000000001"] = 500
    with pytest.raises(DiscoveryError):
        read_detail(job, timeout_seconds=5, client=fake.client())


# --- Workable -----------------------------------------------------------------------------------


def test_workable_folds_a_multi_location_posting_into_one_job():
    fake = FakeAts()
    fake.workable["synthwork"] = fixture("workable_widget.synthetic.json")
    data, office = fetch(fake, "workable", "synthwork", company="SynthWork")
    assert fake.requests == ["https://apply.workable.com/api/v1/widget/accounts/synthwork?details=true"]
    assert (data.source, data.title, data.url) == (
        "workable",
        "Data Scientist",
        "https://apply.workable.com/j/AAAA111111",
    )
    assert data.location == "New York, New York, United States; Berlin, Berlin, Germany"
    assert data.attributes["country"] == "US; DE"
    assert data.description == "SYNTHETIC: model the data."
    assert (data.attributes["department"], data.attributes["employment_type"]) == ("Data", "Full-time")
    assert data.attributes["is_remote"] == "false" and office.attributes["is_remote"] == "true"


@pytest.mark.parametrize("payload", [{"name": "x"}, {"jobs": "none"}, [1]])
def test_a_malformed_workable_response_is_an_error(payload):
    fake = FakeAts()
    fake.workable["x"] = payload
    with pytest.raises(DiscoveryError):
        fetch(fake, "workable", "x")


def test_a_rate_limited_workable_board_is_an_error():
    fake = FakeAts()
    fake.status["synthwork"] = 429
    with pytest.raises(DiscoveryError):
        fetch(fake, "workable", "synthwork")


# --- boards.yaml and the daily fetch ------------------------------------------------------------


def test_boards_accept_the_new_providers_with_title_filters():
    spec = BoardSpec(provider="workable", board="synthwork", title_include=("scientist",))
    assert spec.provider == "workable"
    assert BoardSpec(provider="smartrecruiters", board="SynthCo").board == "SynthCo"


@pytest.fixture
def box(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    s = settings()
    no_delay = s.discovery.smartrecruiters.model_copy(update={"request_delay_seconds": 0})
    s = s.model_copy(update={"discovery": s.discovery.model_copy(update={"smartrecruiters": no_delay})})
    fake = FakeAts()
    box = Toolbox(s, Store(tmp_path / "agent.sqlite", s), data_dir=data, http_client=fake.client())
    box.fake = fake
    (data / "intent.yaml").write_text(
        yaml.safe_dump({"intent": BASE_INTENT, "vocabulary": BASE_VOCAB}, allow_unicode=True), encoding="utf-8"
    )
    box.initialize_intent(str(data / "intent.yaml"))
    return box


def test_the_daily_fetch_reads_smartrecruiters_text_only_for_new_kept_jobs(box):
    fake = box.fake
    fake.sr["synthco"] = [sr_posting(1, "Machine Learning Engineer"), sr_posting(2, "Account Executive"), sr_posting(3)]
    fake.sr_details["7000000000000003"] = 500
    entry = {"provider": "smartrecruiters", "board": "synthco", "company": "SynthCo", "title_include": ["engineer"]}
    (box.data_dir / "boards.yaml").write_text(yaml.safe_dump({"boards": [entry]}), encoding="utf-8")
    (report,) = box.fetch_boards(wait=True)["boards"]
    assert (report["fetched"], report["filtered_out"], report["new"], report["detail_errors"]) == (3, 1, 1, 1)
    details = [url for url in fake.requests if "/postings/" in url]
    assert [url.rsplit("/", 1)[-1] for url in details] == ["7000000000000001", "7000000000000003"]
    (stored,) = box.store.jobs()
    assert stored.title == "Machine Learning Engineer" and "train & ship models" in stored.description
    del fake.sr_details["7000000000000003"]
    fake.requests.clear()
    assert box.fetch_boards(wait=True)["boards"][0]["new"] == 1
    assert [url.rsplit("/", 1)[-1] for url in fake.requests if "/postings/" in url] == ["7000000000000003"]


def test_a_board_token_may_hold_a_dot_like_a_domain_name():
    requests = []

    def handler(request):
        requests.append(request.url.path)
        return httpx.Response(200, json={"jobs": []})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    assert fetch_board("ashby", "affinity.co", company="", timeout_seconds=5, client=client) == []
    assert requests == ["/posting-api/job-board/affinity.co"]
    for board in ("..", ".hidden", "a/b", "a\\b"):
        with pytest.raises(DiscoveryError):
            fetch_board("ashby", board, company="", timeout_seconds=5, client=client)
