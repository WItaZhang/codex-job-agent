"""Synthetic held jobs, resumed batches and local notifications."""

import dataclasses

import pytest

from tests.apply.fakes import (
    FakeRunner,
    add_jobs,
    application_box,
    write_applicant,
    write_letters,
)


def make_gate_box(tmp_path, *, config=None):
    box = application_box(tmp_path, config=config)
    box.notifier = lambda title, body: box.notices.append((title, body))
    box.notices = []
    write_applicant(box.data_dir)
    return box


@pytest.fixture
def box(tmp_path):
    return make_gate_box(tmp_path)


FAKE_CLAUDE_ENV = """#!/usr/bin/env python3
import json, os, sys
prompt = sys.stdin.read()
argv = sys.argv[1:]
mcp = argv[argv.index("--mcp-config") + 1]
open(os.environ["FAKE_ARGS"], "w").write(json.dumps(
    {"argv": argv, "prompt": prompt, "mcp": open(mcp).read(), "key": os.environ.get("CAPSOLVER_API_KEY")}))
print(json.dumps({"type": "result", "result": "RESULT:APPLIED"}), flush=True)
"""

DAY = "2026-10-14"

COMPANIES = ["Co0", "Co1", "Co2", "Co3", "Co4", "Stripe, Inc.", "Acme", "Beta"]  # 1-5 review, 6 careful, 7-8 submit

ACME_TAB = {"id": "N7", "url": "https://careers.acme.test/login", "generation": "synthetic"}


class GateRunner(FakeRunner):
    """FakeRunner whose auto-submitted runs also say which tab a held job stopped in, as ChromeRunner does."""

    def __init__(self, outcomes=None, tabs=None):
        super().__init__(outcomes)
        self.tabs = tabs or {}

    def __call__(self, spec):
        outcome = super().__call__(spec)
        return dataclasses.replace(outcome, tab=self.tabs.get(spec.job_id)) if outcome.status == "held" else outcome


def step(box, batch=None, summary=None):
    batch = batch or box.prepare_apply_batch(DAY)
    box.start_applying(batch["batch_id"], summary or batch["summary"])
    return batch


def both_steps(box):
    batch = step(box)
    return step(box, batch, box.apply_status()["next"]["summary"])


STEP2 = "https://careers.acme.test/apply/step2"  # where the user's sign-in left Acme's tab


def held_three(box):
    """2 Co1 (reviewed, CAPTCHA, its tab N2-j01), 7 Acme (auto-submit, login, tab N7 still open) and 8 Beta
    (auto-submit, CAPTCHA, its tab deliberately closed by an unattended run)."""
    jobs = add_jobs(box, COMPANIES)
    write_letters(box, jobs)
    box.apply_runner = GateRunner(
        {
            "j01": ("failed", "captcha", ["jobs.example.test: tick the human check"]),
            "j06": ("held", "login_issue", ["careers.acme.test: sign in to continue"]),
            "j07": ("held", "captcha", ["careers.beta.test: tick the human check"]),
        },
        tabs={"j06": ACME_TAB, "j07": {"id": "N8", "url": "https://careers.beta.test/apply"}},
    )
    batch = both_steps(box)
    box.store.update_hold("j07", tab_id=None, generation=None, closed_by_runner=True)
    box.form_fill_runner.tabs.append({"id": "N7", "type": "page", "url": STEP2})  # the user signed in there
    box.apply_runner.outcomes = {}  # from now on every run goes through
    box.notices.clear()
    return batch


HELD = ["j01", "j06", "j07"]


def resumed(box, job_ids=HELD):
    plan = box.prepare_resume(job_ids)
    box.resume_applying(plan["job_ids"], plan["summary"])
    return plan
