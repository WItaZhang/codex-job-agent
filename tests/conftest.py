"""Isolate external services and give each synthetic scenario a fresh store."""

import httpx
import pytest

from intent_job_agent.applications import liveness
from tests.support import World


@pytest.fixture(autouse=True)
def offline_liveness(monkeypatch):
    """No apply step in a test checks a real site before it starts a job: every check fails to connect, so it says
    nothing and the job runs as before. Tests of the check pass their own client."""

    def refuse(request):
        raise httpx.ConnectError("tests are offline", request=request)

    monkeypatch.setattr(liveness, "new_client", lambda settings: httpx.Client(transport=httpx.MockTransport(refuse)))
    monkeypatch.setattr(liveness, "pause", lambda seconds: None)  # no real wait between the refused requests


@pytest.fixture(autouse=True)
def isolated_gmail_paths(tmp_path, monkeypatch):
    """No test may inspect the developer's Gmail credentials or start a real mailbox check."""
    monkeypatch.setenv("GMAIL_OAUTH_PATH", str(tmp_path / "synthetic-gmail" / "oauth.json"))
    monkeypatch.setenv("GMAIL_CREDENTIALS_PATH", str(tmp_path / "synthetic-gmail" / "credentials.json"))


@pytest.fixture
def world(tmp_path):
    return World(tmp_path)


@pytest.fixture
def make_world(tmp_path):
    counter = {"n": 0}

    def factory(**kw):
        counter["n"] += 1
        path = tmp_path / f"w{counter['n']}"
        path.mkdir()
        return World(path, **kw)

    return factory
