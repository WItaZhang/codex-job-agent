"""Synthetic live handoff with a controllable clock and an in-memory browser."""

import pytest

from intent_job_agent import apply_bridge
from intent_job_agent.domain import InvariantError
from intent_job_agent.form_fill import readback
from tests.apply.fakes import FormFillFake, add_jobs, write_letters
from tests.apply.gates import make_gate_box
from tests.support import settings

DAY = "2026-10-14"

COMPANIES = ["Stripe, Inc.", "Acme", "Beta"]  # 1 careful (form-fill module), 2 and 3 auto-submitted

CAPTCHA_NOTE = "careers.acme.test: tick the human check"


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


class Browser(FormFillFake):
    """The applying Chrome as the form-fill fake has it, plus closing a tab by its id."""

    def __init__(self, box):
        super().__init__(box)
        self.closed, self.close_fails = [], False

    def close_tab(self, target) -> bool:
        if self.close_fails:
            raise readback.ReadbackError("the page did not answer")
        self.closed.append(target["id"])
        before = len(self.tabs)
        self.tabs = [tab for tab in self.tabs if tab["id"] != target["id"]]
        return len(self.tabs) < before


class SeqRunner:
    """Stands in for ChromeRunner: each job's outcomes in turn (then it goes through); a held job's tab opens in the
    fake Chrome, as the agent's own new tab does."""

    def __init__(self, box, plan=None, prefix="A"):
        self.box, self.plan, self.prefix = box, {k: list(v) for k, v in (plan or {}).items()}, prefix
        self.calls, self.opened = [], {}

    def __call__(self, spec):
        self.calls.append(spec)
        seq = self.plan.get(spec.job_id)
        status, reason, notes = seq.pop(0) if seq else ("waiting" if spec.mode == "stop" else "applied", None, [])
        tab = None
        if status == "held":
            if spec.resume_tab:
                tab = next(t for t in self.box.form_fill_runner.tabs if t["id"] == spec.resume_tab)
            else:
                self.opened[spec.job_id] = self.opened.get(spec.job_id, 0) + 1
                tab = {"id": f"{self.prefix}{self.opened[spec.job_id]}-{spec.job_id}", "type": "page"}
                tab["url"] = f"https://jobs.example.test/{spec.job_id}/apply"
                self.box.form_fill_runner.tabs.append(tab)
            tab = {"id": tab["id"], "url": tab["url"], "generation": "synthetic"}
        return apply_bridge.ApplyOutcome(status, reason, list(notes), tab=tab)


class User:
    """Stands in for the waits of a live re-run (Toolbox.sleep): the clock moves on, and at each look the user does
    the next thing in `script` (None: nothing yet). What apply_status showed at each look is kept."""

    def __init__(self, box, *script):
        self.box, self.script, self.seen, self.errors = box, list(script), [], []

    def __call__(self, seconds):
        self.seen.append(self.box.apply_status().get("needs_you"))
        if self.script:
            action = self.script.pop(0)
            if action is not None:
                try:
                    action(self.box)
                except InvariantError as error:
                    self.errors.append(str(error))
        self.box.clock.now += seconds


def says(answer, **kwargs):
    return lambda box: box.gate_reply(answer, **kwargs)


@pytest.fixture
def box(tmp_path):
    s = settings()
    s = s.model_copy(update={"apply": s.apply.model_copy(update={"review_first": 0})})
    box = make_gate_box(tmp_path, config=s)
    box.apply_runner = SeqRunner(box)
    box.form_fill_runner = Browser(box)
    box.clock = Clock()
    box.sleep = lambda seconds: setattr(box.clock, "now", box.clock.now + seconds)
    return box


def step(box, plan, **options):
    jobs = add_jobs(box, COMPANIES)
    write_letters(box, jobs)
    box.apply_runner = SeqRunner(box, plan)
    batch = box.prepare_apply_batch(DAY)
    box.start_applying(batch["batch_id"], batch["summary"], **options)
    return batch


def listed(box):
    """An unattended step leaves three jobs on the list: 1 Stripe (careful, CAPTCHA), 2 Acme (CAPTCHA) and 3 Beta
    (login), their tabs closed."""
    step(
        box,
        {
            "j00": [("failed", "captcha", ["jobs.example.test: tick the human check"])],
            "j01": [("held", "captcha", [CAPTCHA_NOTE])],
            "j02": [("held", "login_issue", ["careers.beta.test: sign in to continue"])],
        },
        unattended=True,
    )
    box.notices.clear()


def live(box, job_ids=None, gates=None, *script, plan=None):
    """Re-run the list live, the user doing `script` at the looks."""
    box.apply_runner = SeqRunner(box, plan, prefix="R")
    user = box.sleep = User(box, *script)
    prepared = box.prepare_resume(job_ids, gates, live=True)
    box.resume_applying(prepared["job_ids"], prepared["summary"], live=True)
    return user
