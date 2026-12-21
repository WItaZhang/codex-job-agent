"""Serve synthetic ATS pages and board settings without network access."""

import httpx
import pytest
import yaml

from intent_job_agent.store import Store
from intent_job_agent.tools import Toolbox
from tests.support import BASE_INTENT, BASE_VOCAB, settings

DAY1, DAY2 = "2026-10-08", "2026-10-09"


def greenhouse_job(n: int, title: str = "Machine Learning Engineer") -> dict:
    return {
        "id": n,
        "title": title,
        "absolute_url": f"https://boards.greenhouse.io/acme/jobs/{n}",
        "location": {"name": "San Francisco, CA"},
        "content": "&lt;p&gt;SYNTHETIC: build &amp;amp; ship models&lt;/p&gt;",
        "departments": [{"name": "Engineering"}],
        "updated_at": "2026-10-01T00:00:00Z",
    }


def lever_job(n: int, title: str = "Backend Engineer") -> dict:
    return {
        "id": f"lev-{n}",
        "text": title,
        "hostedUrl": f"https://jobs.lever.co/beta/lev-{n}",
        "applyUrl": f"https://jobs.lever.co/beta/lev-{n}/apply",
        "categories": {"location": "New York, NY", "commitment": "Full-time", "team": "Platform"},
        "descriptionPlain": "SYNTHETIC posting",
        "lists": [],
        "salaryRange": {"currency": "USD", "interval": "per-year-salary", "min": 150000, "max": 200000},
    }


def ashby_job(n: int, listed: bool = True) -> dict:
    return {
        "title": "Research Scientist",
        "jobUrl": f"https://jobs.ashbyhq.com/gamma/0000000{n}-aaaa-bbbb-cccc-dddddddddddd",
        "applyUrl": f"https://jobs.ashbyhq.com/gamma/0000000{n}-aaaa-bbbb-cccc-dddddddddddd/application",
        "location": "Remote - US",
        "isRemote": True,
        "isListed": listed,
        "descriptionPlain": "SYNTHETIC posting",
        "compensation": {
            "summaryComponents": [
                {
                    "compensationType": "Salary",
                    "interval": "1 YEAR",
                    "currencyCode": "USD",
                    "minValue": 180000,
                    "maxValue": 240000,
                }
            ]
        },
    }


class FakeBoards:
    """Serves SYNTHETIC board payloads; boards listed in `failing` answer HTTP 500."""

    def __init__(self):
        self.greenhouse: dict[str, list[dict]] = {}
        self.lever: dict[str, list[dict]] = {}
        self.ashby: dict[str, list[dict]] = {}
        self.failing: set[str] = set()
        self.requests: list[str] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(str(request.url))
        host, parts = request.url.host, request.url.path.strip("/").split("/")
        board = parts[-2] if host == "boards-api.greenhouse.io" else parts[-1]
        if board in self.failing:
            return httpx.Response(500)
        if host == "boards-api.greenhouse.io":
            jobs = self.greenhouse[board]
            return httpx.Response(200, json={"jobs": jobs, "meta": {"total": len(jobs)}})
        if host == "api.lever.co":
            skip, limit = int(request.url.params["skip"]), int(request.url.params["limit"])
            return httpx.Response(200, json=self.lever[board][skip : skip + limit])
        if host == "api.ashbyhq.com":
            return httpx.Response(200, json={"jobs": self.ashby[board]})
        return httpx.Response(404)

    def client(self) -> httpx.Client:
        return httpx.Client(transport=httpx.MockTransport(self.handler))


@pytest.fixture
def fake():
    return FakeBoards()


@pytest.fixture
def box(tmp_path, fake):
    data = tmp_path / "data"
    data.mkdir()
    s = settings()
    box = Toolbox(s, Store(tmp_path / "agent.sqlite", s), data_dir=data, http_client=fake.client())
    (data / "intent.yaml").write_text(
        yaml.safe_dump({"intent": BASE_INTENT, "vocabulary": BASE_VOCAB}, allow_unicode=True), encoding="utf-8"
    )
    box.initialize_intent(str(data / "intent.yaml"))
    return box


def write_boards(box, boards: list[dict]) -> None:
    (box.data_dir / "boards.yaml").write_text(yaml.safe_dump({"boards": boards}), encoding="utf-8")
