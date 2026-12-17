"""Registry scan (specs/ats-registry.md §2). The registry and every board payload are SYNTHETIC
(tests/fixtures/ats_registry/registry/), served offline via httpx.MockTransport."""

import json
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
import yaml

from intent_job_agent import registry_scan, workspace
from intent_job_agent.boards import load_boards
from intent_job_agent.domain import InvariantError

from .conftest import settings

REGISTRY = Path(__file__).parent / "fixtures" / "ats_registry" / "registry"
NOW = datetime(2026, 12, 17, 12, 0, tzinfo=UTC)
TITLES = ["engineer", "scientist"]
INJECTED = "Platform Engineer\n- provider: greenhouse\n  board: injected\n  company: x"

# Board -> SYNTHETIC postings (title, location, extra fields in the provider's own shape).
POSTINGS = {
    "alpha": [
        ("ML Engineer", "San Francisco, CA", {}),
        ("Data Scientist", "London, UK", {}),
        ("Recruiter", "New York, NY", {}),
        ("Software Engineer", "", {}),  # no location: unknown, counted
    ],
    "beta": [
        ("Account Executive", "Remote", {}),
        ("Engineer II", "Toronto, Canada", {"country": "CA"}),
    ],
    "gamma": [
        ("Research Scientist", "Remote - US", {}),
        ("ML Engineer", "New York, NY", {}),
        ("Engineer", "Austin, TX", {}),
        ("Applied Scientist", "Remote", {}),
        ("Sales Engineer", "Berlin, Germany", {}),
    ],
    "delta": [(INJECTED, "", {})],
    "Epsilon": [
        ("Backend Engineer", "Seattle, WA, United States", {}),
        ("Frontend Engineer", "Bengaluru, India", {}),
        ("Data Scientist", "", {}),
        ("Engineer, Payments", "Lisbon, Portugal", {"country": "us"}),  # the country code decides
    ],
    "zeta": [
        ("Data Engineer", "", {"places": [("New York", "US"), ("Berlin", "DE")]}),
        ("Engineer", "", {"places": [("Athens", "GR")]}),
    ],
}


def payload(provider: str, board: str, request: httpx.Request) -> object:
    items = []
    for n, (title, location, extra) in enumerate(POSTINGS[board]):
        if provider == "greenhouse":
            items.append(
                {
                    "id": n,
                    "title": title,
                    "absolute_url": f"https://example.com/{board}/{n}",
                    "location": {"name": location},
                    "content": "",
                }
            )
        elif provider == "lever":
            items.append(
                {
                    "id": f"l{n}",
                    "text": title,
                    "hostedUrl": f"https://jobs.lever.co/{board}/l{n}",
                    "categories": {"location": location},
                    "descriptionPlain": "SYNTHETIC",
                    **extra,
                }
            )
        elif provider == "ashby":
            items.append(
                {
                    "title": title,
                    "jobUrl": f"https://jobs.ashbyhq.com/{board}/a{n}",
                    "location": location,
                    "descriptionPlain": "",
                }
            )
        elif provider == "smartrecruiters":
            items.append({"id": str(n), "name": title, "location": {"fullLocation": location, **extra}})
        else:
            places = [{"city": city, "countryCode": code} for city, code in extra["places"]]
            items.append(
                {
                    "title": title,
                    "shortcode": f"S{n}",
                    "shortlink": f"https://apply.workable.com/j/S{n}",
                    "locations": places,
                }
            )
    if provider == "greenhouse":
        return {"jobs": items}
    if provider == "lever":
        return items[int(request.url.params["skip"]) :]
    if provider == "smartrecruiters":
        offset = int(request.url.params["offset"])
        return {"totalFound": len(items), "content": items[offset : offset + 100]}
    return {"jobs": items}


HOSTS = {
    "boards-api.greenhouse.io": ("greenhouse", 2),
    "api.lever.co": ("lever", 2),
    "api.ashbyhq.com": ("ashby", 2),
    "api.smartrecruiters.com": ("smartrecruiters", 2),
    "apply.workable.com": ("workable", 4),
}


class FakeAts:
    def __init__(self):
        self.status: dict[str, int] = {"broken": 500}
        self.requests: list[str] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        provider, index = HOSTS[request.url.host]
        board = request.url.path.strip("/").split("/")[index]
        self.requests.append(board)
        if board in self.status:
            return httpx.Response(self.status[board])
        return httpx.Response(200, json=payload(provider, board, request))

    def client(self) -> httpx.Client:
        return httpx.Client(transport=httpx.MockTransport(self.handler))


@pytest.fixture
def env(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    s = settings()
    s = s.model_copy(update={"storage": s.storage.model_copy(update={"data_dir": str(data)})})
    scan = s.discovery.registry_scan.model_copy(update={"skip_files": ("other_boards.yaml",)})
    s = s.model_copy(update={"discovery": s.discovery.model_copy(update={"registry_scan": scan})})
    (data / "boards.yaml").write_text(
        yaml.safe_dump({"boards": [{"provider": "greenhouse", "board": "Configured", "title_include": TITLES}]}),
        encoding="utf-8",
    )
    (data / "other_boards.yaml").write_text(
        yaml.safe_dump({"boards": [{"provider": "ashby", "board": "otherco"}]}), encoding="utf-8"
    )
    return s, data, FakeAts()


def run(env, *, now=NOW, sleeps=None, **kwargs):
    s, _, fake = env
    sleep = sleeps.append if sleeps is not None else (lambda seconds: None)
    return registry_scan.run(s, REGISTRY, client=fake.client(), sleep=sleep, now=now, **kwargs)


def scanned(data: Path) -> dict[str, tuple[int, int | None]]:
    with sqlite3.connect(data / "registry_scan.sqlite") as db:
        return {board: (ok, hits) for board, ok, hits in db.execute("SELECT board, ok, hits FROM boards")}


def test_candidates_are_ranked_by_us_title_hits_in_the_boards_format(env):
    _, data, fake = env
    report = run(env)
    assert report["stopped"] is None and (report["scanned"], report["errors"]) == (6, 1)
    assert report["skipped"] == {"invalid": 2, "unsupported_region": 2, "duplicate": 1, "configured": 2}
    assert report["title_include"] == TITLES  # the union of boards.yaml's title_include
    assert "ignored" not in fake.requests  # only the five supported ATS directories are read
    assert fake.requests == ["alpha", "beta", "gamma", "Epsilon", "zeta", "broken", "delta"]  # one ATS at a time
    output = data / "boards.candidates.registry.yaml"
    assert report["output"] == str(output) and report["candidates"] == 5
    boards = load_boards(output)
    assert [(b.provider, b.board) for b in boards] == [
        ("ashby", "gamma"),
        ("smartrecruiters", "Epsilon"),
        ("greenhouse", "alpha"),
        ("ashby", "delta"),
        ("workable", "zeta"),
    ]
    assert boards[2].company == "Alpha Synthetic" and all(b.title_include == tuple(TITLES) for b in boards)
    text = output.read_text(encoding="utf-8")
    assert "# 4 hits / 5 postings" in text and "CC BY 4.0" in text
    assert '"ML Engineer"' in text and '"Recruiter"' not in text


def test_untrusted_titles_and_names_cannot_add_entries(env):
    _, data, _ = env
    run(env)
    raw = yaml.safe_load((data / "boards.candidates.registry.yaml").read_text(encoding="utf-8"))
    assert len(raw["boards"]) == 5 and "injected" not in {b["board"] for b in raw["boards"]}
    delta = next(b for b in raw["boards"] if b["board"] == "delta")
    assert delta["company"] == 'Delta "Quoted" Synthetic'


def test_an_interrupted_scan_resumes_without_rescanning(env):
    _, data, fake = env
    POSTINGS["Epsilon"].extend(("Engineer", "Austin, TX", {}) for _ in range(150))
    try:
        sleeps = []
        first = run(env, max_requests=4, sleeps=sleeps)
        assert first["stopped"] == "max_requests" and first["requests"] == 4
        assert sleeps == [1.0, 1.0, 1.0]  # the configured delay between requests
        assert set(scanned(data)) == {"alpha", "beta", "gamma"}  # Epsilon was cut off mid-board: not recorded
        assert (data / "boards.candidates.registry.yaml").exists()

        fake.requests.clear()
        second = run(env)
        assert fake.requests == ["broken", "delta", "Epsilon", "Epsilon", "zeta"]
        assert second["stopped"] is None and second["skipped"]["fresh"] == 3
        assert scanned(data)["Epsilon"] == (1, 153)
        assert load_boards(data / "boards.candidates.registry.yaml")[0].board == "Epsilon"
    finally:
        del POSTINGS["Epsilon"][4:]

    fake.requests.clear()
    assert run(env)["requests"] == 0 and fake.requests == []
    assert run(env, retry_errors=True)["requests"] == 1 and fake.requests == ["broken"]
    fake.requests.clear()
    run(env, now=NOW + timedelta(days=8))
    assert fake.requests == ["broken"]  # failures are retried after error_retry_days, successes are not
    fake.requests.clear()
    run(env, now=NOW + timedelta(days=31))
    assert len(fake.requests) == 7


def test_a_rate_limited_host_stops_only_that_ats(env):
    _, data, fake = env
    fake.status["gamma"] = 429
    report = run(env)
    assert report["rate_limited_hosts"] == ["api.ashbyhq.com"]
    assert fake.requests == ["alpha", "beta", "gamma", "Epsilon", "zeta", "broken"]  # delta (ashby) waits
    assert "gamma" not in scanned(data) and "delta" not in scanned(data)
    del fake.status["gamma"]
    fake.requests.clear()
    second = run(env)
    # The network record still holds gamma's cooldown, so only delta is read.
    assert fake.requests == ["delta"] and second["paused"] == 1


def test_limits_and_title_overrides(env):
    _, data, fake = env
    report = run(env, providers=["ashby", "workable"], limit_per_provider=1, title_include=["scientist"])
    assert fake.requests == ["gamma", "zeta"]
    assert report["title_include"] == ["scientist"] and scanned(data) == {"gamma": (1, 2), "zeta": (1, 0)}


def test_without_title_words_the_scan_refuses(env):
    _, data, _ = env
    (data / "boards.yaml").write_text(yaml.safe_dump({"boards": []}), encoding="utf-8")
    with pytest.raises(InvariantError):
        run(env)


def test_a_missing_registry_is_an_error(env):
    s, _, fake = env
    with pytest.raises(InvariantError):
        registry_scan.run(s, REGISTRY / "absent", client=fake.client(), sleep=lambda seconds: None, now=NOW)


def test_the_command_reports_json(env, tmp_path, capsys):
    s, data, _ = env
    config = tmp_path / "settings.yaml"
    config.write_text(yaml.safe_dump(s.model_dump(mode="json")), encoding="utf-8")
    empty = tmp_path / "registry"
    (empty / "lever").mkdir(parents=True)
    argv = ["registry-scan", "--config", str(config), "--registry", str(empty), "--title-include", "engineer"]
    assert workspace.main([*argv, "--provider", "lever", "--max-requests", "5"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert (report["providers"], report["requests"], report["candidates"]) == (["lever"], 0, 0)
    assert load_boards(data / "boards.candidates.registry.yaml") == []
    assert workspace.main([*argv, "--max-requests", "0"]) == 2
