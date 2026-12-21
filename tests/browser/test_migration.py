"""Synthetic migration contract: no HTTP rediscovery or bare ports in product CDP consumers."""

import inspect

import pytest

from intent_job_agent import apply_bridge
from intent_job_agent.browser import monitor
from intent_job_agent.form_fill import checkpoint, readback
from tests.support import settings


@pytest.mark.parametrize(
    "function",
    [
        readback.list_targets,
        readback._read_live,
        readback._glance,
        monitor.cdp_targets,
        checkpoint.LiveBrowser.__init__,
        apply_bridge.mcp_config,
    ],
)
def test_consumers_do_not_rediscover_browser_by_http_port(function):
    assert "http://127.0.0.1:" not in inspect.getsource(function)
    assert "http://localhost:" not in inspect.getsource(function)


def test_checkpoint_rejects_port_only_execution_config():
    assert "binding" in checkpoint.Config.model_fields
    assert "port" not in checkpoint.Config.model_fields


def test_mcp_refuses_bare_port():
    from intent_job_agent.domain import InvariantError

    with pytest.raises(InvariantError):
        apply_bridge.mcp_config(settings(), 9222)


def test_checkpoint_identity_failure_never_says_carry_on():
    from intent_job_agent.browser.browser_session import BrowserIdentityLost

    def missing():
        raise BrowserIdentityLost("synthetic lost identity")

    worker = checkpoint.Worker(missing, interval=0.01, timeout=0.05)
    worker.start()
    try:
        answer = worker.checkpoint("blank", "http://127.0.0.1/synthetic")
        assert "browser_identity_lost" in answer and "STOP" in answer
        assert "Carry on" not in answer
    finally:
        worker.stop()


def test_pdf_renderer_always_uses_a_fresh_empty_profile(tmp_path, monkeypatch):
    from pathlib import Path

    from intent_job_agent.vendor.applypilot import config

    seen = []
    monkeypatch.setattr(config, "get_chrome_path", lambda: "synthetic-chrome")

    def render(args, **kwargs):
        path = Path(next(a.split("=", 1)[1] for a in args if a.startswith("--user-data-dir=")))
        assert not path.exists()
        assert path.parent.is_dir() and path.parent != tmp_path
        seen.append(path)
        (tmp_path / "letter.pdf").write_bytes(b"%PDF synthetic")

    monkeypatch.setattr(apply_bridge.subprocess, "run", render)
    monkeypatch.setattr(apply_bridge, "pdf_page_count", lambda _: 1)
    apply_bridge.render_letter_pdf("synthetic", tmp_path / "letter.pdf", "Synthetic", "2026-10-23")
    assert len(seen) == 1 and not seen[0].parent.exists()
