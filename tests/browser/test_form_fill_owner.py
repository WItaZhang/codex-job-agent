"""Deterministic synthetic form-fill coordination recovery barriers."""

import threading

import pytest

from intent_job_agent.browser import watchdog
from intent_job_agent.tools.apply import runs, session
from tests.apply import batches

box = batches.silent_box


@pytest.mark.parametrize("status", ["running", "done"])
def test_known_fill_running_or_finishing_is_not_killed(box, monkeypatch, status):
    owner = session.process_owner(box)
    box.store.begin_activity(owner, "form_fill", run_id="synthetic-fill")
    box._form_fill_run = {"run_id": "synthetic-fill", "status": "running", "closed": False}
    reached, release = threading.Event(), threading.Event()
    original = runs.sync_apply_results

    def barrier(box):
        original(box)
        reached.set()
        assert release.wait(3)

    monkeypatch.setattr(runs, "sync_apply_results", barrier)
    monkeypatch.setattr(watchdog, "kill_agent", lambda *a: pytest.fail("known fill killed"))
    monkeypatch.setattr(watchdog, "kill_orphans", lambda *a: pytest.fail("known fill orphan kill"))
    monkeypatch.setattr(runs, "close_interrupted", lambda *a: pytest.fail("fill wrote application state"))
    errors = []

    def recover():
        try:
            box.apply_status()
        except BaseException as error:
            errors.append(error)

    worker = threading.Thread(target=recover)
    worker.start()
    assert reached.wait(3)
    box._form_fill_run["status"] = status
    release.set()
    worker.join(3)
    assert not worker.is_alive() and not errors
    assert box.store.activity()["run_id"] == "synthetic-fill"
    assert box.store.apply_attempts() == []


def test_lost_fill_only_ends_its_coordination_record(box, monkeypatch):
    box.store.begin_activity((999999, "dead"), "form_fill", run_id="lost-fill")
    called = []
    reached, release = threading.Event(), threading.Event()

    def dead(*args):
        reached.set()
        assert release.wait(3)
        return False

    monkeypatch.setattr(watchdog, "alive", dead)
    monkeypatch.setattr(watchdog, "kill_agent", lambda *a: called.append(a))
    monkeypatch.setattr(watchdog, "kill_orphans", lambda *a: None)
    monkeypatch.setattr(runs, "close_interrupted", lambda *a: pytest.fail("not an application"))
    errors = []

    def recover():
        try:
            runs.recover(box)
        except BaseException as error:
            errors.append(error)

    worker = threading.Thread(target=recover)
    worker.start()
    assert reached.wait(3)
    assert called == []
    assert box.store.activity()["run_id"] == "lost-fill"
    release.set()
    worker.join(3)
    assert not worker.is_alive() and not errors
    assert len(called) == 1
    assert box.store.activity() is None
    assert box.store.apply_attempts() == []


def test_another_toolbox_in_same_process_cannot_take_over_fill(box, monkeypatch):
    from intent_job_agent.domain import InvariantError
    from intent_job_agent.store import Store
    from intent_job_agent.tools import Toolbox

    owner = session.process_owner(box)
    box.store.begin_activity(owner, "form_fill", run_id="synthetic-fill")
    box._form_fill_run = {"run_id": "synthetic-fill", "status": "running", "closed": False}
    other = Toolbox(box.settings, Store(box.store.path, box.settings), data_dir=box.data_dir)
    monkeypatch.setattr(watchdog, "kill_agent", lambda *a: pytest.fail("active fill killed"))
    with pytest.raises(InvariantError, match="独立填表"):
        runs.refuse_other_session(other)
    assert box.store.activity()["run_id"] == "synthetic-fill"


def test_identity_lost_before_launch_stops_batch_without_attempt(box):
    from tests.apply.batches import batch_of
    from tests.apply.fakes import FakeRunner

    box.settings = box.settings.model_copy(update={"apply": box.settings.apply.model_copy(update={"review_first": 0})})
    batch = batch_of(box)
    box.apply_runner = FakeRunner({"j00": ("pending", "browser_identity_lost_before_launch", ["synthetic"])})
    box.start_applying(batch["batch_id"], batch["summary"])
    assert box.apply_status()["status"] == "stopped"
    assert box.store.apply_attempts() == []
    assert all(r["status"] == "pending" for r in box.store.applications().values())
    assert len(box.apply_runner.calls) == 1
