"""Issue #1, spec examples 1-2: when a discovery or board fetch cannot record its run (on native Windows `ps` is
missing), the tool says it did not start and why, its status is failed, and a later call can start again.
All data here is SYNTHETIC and offline."""

import pandas as pd
import pytest
import yaml

from intent_job_agent import watchdog
from intent_job_agent.domain import InvariantError
from intent_job_agent.store import Store
from intent_job_agent.tools import Toolbox
from intent_job_agent.vendor.applypilot.discovery import jobspy as ap_jobspy

from .conftest import BASE_INTENT, BASE_VOCAB, settings

LONG = "SYNTHETIC posting. " + "Build and ship machine learning systems with a small team. " * 8


@pytest.fixture(autouse=True)
def no_llm_keys(monkeypatch):
    for key in ("GEMINI_API_KEY", "OPENAI_API_KEY", "LLM_URL", "INTENT_AGENT_PROXY"):
        monkeypatch.delenv(key, raising=False)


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
    searches = {
        "queries": [{"query": "machine learning engineer", "tier": 1}],
        "locations": [{"location": "San Francisco, CA", "remote": False}],
    }
    (data / "searches.yaml").write_text(yaml.safe_dump(searches), encoding="utf-8")
    (data / "boards.yaml").write_text(yaml.safe_dump({"boards": []}), encoding="utf-8")
    return box


def no_ps():
    """watchdog.me() on native Windows before the fix: the process table comes from `ps`, which is not there."""
    raise FileNotFoundError(2, "The system cannot find the file specified", "ps")


def one_posting(**kwargs):
    return pd.DataFrame(
        [
            {
                "site": "indeed",
                "job_url": "https://www.indeed.com/viewjob?jk=synthetic1",
                "job_url_direct": "https://careers.example.com/jobs/1",
                "title": "Machine Learning Engineer",
                "company": "Acme",
                "location": "San Francisco, CA",
                "is_remote": False,
                "description": LONG,
            }
        ]
    )


@pytest.mark.parametrize("wait", [False, True])
def test_discovery_that_cannot_record_its_run_fails_and_can_start_again(box, monkeypatch, wait):
    """Spec example 1."""
    real_me = watchdog.me
    monkeypatch.setattr(ap_jobspy, "scrape_jobs", one_posting)
    monkeypatch.setattr(watchdog, "me", no_ps)

    with pytest.raises(InvariantError) as caught:
        box.discover_jobs(sources=["jobspy"], enrich=False, wait=wait)
    message = str(caught.value)
    assert "did not start" in message and "FileNotFoundError" in message

    status = box.discovery_status()
    assert status["status"] == "failed"
    assert "FileNotFoundError" in status["error"] and status["error"] in message

    monkeypatch.setattr(watchdog, "me", real_me)
    result = box.discover_jobs(sources=["jobspy"], enrich=False, wait=True)
    assert result["status"] == "done", result
    assert result["synced"]["new"] == 1


@pytest.mark.parametrize("wait", [False, True])
def test_board_fetch_that_cannot_record_its_run_fails_and_can_start_again(box, monkeypatch, wait):
    """Spec example 2."""
    real_me = watchdog.me
    monkeypatch.setattr(watchdog, "me", no_ps)

    with pytest.raises(InvariantError) as caught:
        box.fetch_boards(wait=wait)
    message = str(caught.value)
    assert "did not start" in message and "FileNotFoundError" in message

    status = box.boards_status()
    assert status["status"] == "failed"
    assert "FileNotFoundError" in status["error"] and status["error"] in message

    monkeypatch.setattr(watchdog, "me", real_me)
    assert box.fetch_boards(wait=True) == {"status": "done", "boards": []}
