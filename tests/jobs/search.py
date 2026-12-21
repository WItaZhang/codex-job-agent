"""Synthetic JobSpy data and a search environment without model keys."""

import pandas as pd
import pytest
import yaml

from intent_job_agent.store import Store
from intent_job_agent.tools import Toolbox
from tests.support import BASE_INTENT, BASE_VOCAB, settings

LONG = "SYNTHETIC posting. " + "Build and ship machine learning systems with a small team. " * 8

LLM_KEYS = ("GEMINI_API_KEY", "OPENAI_API_KEY", "LLM_URL")


def row(n: int, **overrides) -> dict:
    base = {
        "site": "indeed",
        "job_url": f"https://www.indeed.com/viewjob?jk=synthetic{n}",
        "job_url_direct": f"https://careers.example.com/jobs/{n}",
        "title": "Machine Learning Engineer",
        "company": "Acme",
        "location": "San Francisco, CA",
        "is_remote": False,
        "description": LONG,
        "min_amount": 150000.0,
        "max_amount": 200000.0,
        "interval": "yearly",
        "currency": "USD",
    }
    return {**base, **overrides}


class FakeJobSpy:
    """Stands in for jobspy.scrape_jobs: returns SYNTHETIC rows per search term and records calls."""

    def __init__(self, rows_by_query: dict[str, list[dict]]):
        self.rows_by_query = rows_by_query
        self.calls: list[dict] = []

    def __call__(self, **kwargs):
        self.calls.append(kwargs)
        return pd.DataFrame(self.rows_by_query.get(kwargs["search_term"], []))


@pytest.fixture(autouse=True)
def no_llm_keys(monkeypatch):
    for key in LLM_KEYS:
        monkeypatch.delenv(key, raising=False)
    monkeypatch.delenv("INTENT_AGENT_PROXY", raising=False)


@pytest.fixture
def box(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    s = settings()
    box = Toolbox(s, Store(tmp_path / "agent.sqlite", s), data_dir=data)
    (data / "intent.yaml").write_text(
        yaml.safe_dump({"intent": BASE_INTENT, "vocabulary": BASE_VOCAB}, allow_unicode=True), encoding="utf-8"
    )
    box.initialize_intent(str(data / "intent.yaml"))
    return box


def searches(box, **cfg) -> None:
    cfg.setdefault("queries", [{"query": "machine learning engineer", "tier": 1}])
    cfg.setdefault("locations", [{"location": "San Francisco, CA", "remote": False}])
    (box.data_dir / "searches.yaml").write_text(yaml.safe_dump(cfg), encoding="utf-8")
