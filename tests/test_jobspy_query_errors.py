"""Issue #1, spec examples 7-9: errors JobSpy only logs (a LinkedIn 429, a blocked page) are reported per query in
sources.jobspy.query_errors, instead of reading as a query that found nothing. All data here is SYNTHETIC and
offline: scrape_jobs is a stand-in that logs on JobSpy's own loggers."""

import logging
import threading

import pandas as pd
import pytest
import yaml

from intent_job_agent.store import Store
from intent_job_agent.tools import Toolbox
from intent_job_agent.vendor.applypilot.discovery import jobspy as ap_jobspy

from .conftest import BASE_INTENT, BASE_VOCAB, settings

LONG = "SYNTHETIC posting. " + "Build and ship machine learning systems with a small team. " * 8
FIRST, SECOND = "machine learning engineer", "data scientist"


def label(query: str) -> str:
    return f'"{query}" in San Francisco, CA [tier 1]'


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
        "queries": [{"query": FIRST, "tier": 1}, {"query": SECOND, "tier": 1}],
        "locations": [{"location": "San Francisco, CA", "remote": False}],
    }
    (data / "searches.yaml").write_text(yaml.safe_dump(searches), encoding="utf-8")
    return box


def posting(n: int) -> dict:
    return {
        "site": "indeed",
        "job_url": f"https://www.indeed.com/viewjob?jk=synthetic{n}",
        "job_url_direct": f"https://careers.example.com/jobs/{n}",
        "title": "Machine Learning Engineer",
        "company": f"Acme {n}",
        "location": "San Francisco, CA",
        "is_remote": False,
        "description": LONG,
    }


class Logged:
    """Stands in for jobspy.scrape_jobs: for each search term, logs (site, level, message) on JobSpy's logger for that
    site (in a thread of its own when `thread`, as JobSpy does with several sites), then returns SYNTHETIC rows."""

    def __init__(self, logs=None, rows=None, thread=False):
        self.logs, self.rows, self.thread = logs or {}, rows or {}, thread

    def __call__(self, **kwargs):
        term = kwargs["search_term"]

        def emit():
            for site, level, message in self.logs.get(term, []):
                logging.getLogger(f"JobSpy:{site}").log(level, message)

        if self.thread:
            worker = threading.Thread(target=emit)
            worker.start()
            worker.join()
        else:
            emit()
        return pd.DataFrame(self.rows.get(term, []))


def discover(box) -> dict:
    result = box.discover_jobs(sources=["jobspy"], enrich=False, wait=True)
    assert result["status"] == "done", result
    return result


@pytest.mark.parametrize("thread", [False, True])
def test_a_rate_limited_query_is_reported_and_the_other_query_still_counts(box, monkeypatch, thread):
    """Spec example 7; with `thread`, example 8 (the error is logged from JobSpy's worker thread)."""
    logs = {SECOND: [("LinkedIn", logging.ERROR, "LinkedIn response status code 429")]}
    monkeypatch.setattr(ap_jobspy, "scrape_jobs", Logged(logs=logs, rows={FIRST: [posting(1)]}, thread=thread))

    result = discover(box)

    report = result["sources"]["jobspy"]
    assert report["error"] is None
    assert report["query_errors"] == [
        {"query": label(SECOND), "site": "linkedin", "http_status": 429, "rate_limited": True}
    ]
    assert result["synced"]["new"] == 1


def test_clean_queries_and_warnings_report_no_errors_and_leave_jobspy_as_it_was(box, monkeypatch):
    """Spec example 9."""
    names = [name for name in logging.Logger.manager.loggerDict if name.startswith("JobSpy:")]
    handlers = {name: list(logging.getLogger(name).handlers) for name in names}
    original = ap_jobspy._run_one_search
    warning = "LinkedIn: empty page at start=25 (the end of the results, or throttled)"
    logs = {FIRST: [("LinkedIn", logging.WARNING, warning)]}
    monkeypatch.setattr(ap_jobspy, "scrape_jobs", Logged(logs=logs, rows={FIRST: [posting(1)], SECOND: [posting(2)]}))

    result = discover(box)

    assert result["sources"]["jobspy"]["query_errors"] == []
    assert result["synced"]["new"] == 2
    assert ap_jobspy._run_one_search is original
    assert {name: list(logging.getLogger(name).handlers) for name in names} == handlers


def test_one_entry_per_query_site_and_status_without_log_text(box, monkeypatch):
    """Spec assumption: only ERROR records count, once per query, site and status; entries carry no log text."""
    logs = {
        SECOND: [
            ("LinkedIn", logging.ERROR, "LinkedIn response status code 429"),
            ("LinkedIn", logging.ERROR, "LinkedIn response status code 429"),
            ("LinkedIn", logging.ERROR, "LinkedIn: unexpected page with no jobs (blocked?)"),
            ("Indeed", logging.ERROR, "Indeed response status code 403"),
            ("Indeed", logging.INFO, "search page: 2"),
            ("ZipRecruiter", logging.ERROR, "ZipRecruiter response status code 403"),
        ]
    }
    monkeypatch.setattr(ap_jobspy, "scrape_jobs", Logged(logs=logs, rows={FIRST: [posting(1)]}))

    report = discover(box)["sources"]["jobspy"]

    assert report["query_errors"] == [
        {"query": label(SECOND), "site": "linkedin", "http_status": 429, "rate_limited": True},
        {"query": label(SECOND), "site": "linkedin", "http_status": None, "rate_limited": False},
        {"query": label(SECOND), "site": "indeed", "http_status": 403, "rate_limited": False},
        # JobSpy's own site name (searches.yaml, stored jobs), not its logger's "ZipRecruiter"
        {"query": label(SECOND), "site": "zip_recruiter", "http_status": 403, "rate_limited": False},
    ]
