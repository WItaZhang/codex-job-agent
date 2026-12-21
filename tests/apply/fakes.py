"""Fakes for /apply steps whose jobs go through the form-fill module.
All data is SYNTHETIC; nothing here starts Chrome, Claude Code or a browser."""

import json
from pathlib import Path

import pytest
import yaml

from intent_job_agent import apply_bridge
from intent_job_agent.browser.browser_session import BrowserBinding
from intent_job_agent.domain import Job
from intent_job_agent.form_fill import readback
from intent_job_agent.form_fill.models import PageState, ReadField
from tests.support import make_box

ANSWERS = """# SYNTHETIC test data
version: 1
entries:
  name.legal:
    from_profile: personal.full_name
  name.first:
    answer: Sam
    kind: text
  name.last:
    answer: Example
    kind: text
  contact.email:
    from_profile: personal.email
  work_auth.authorized_us:
    answer: "Yes"
    kind: yes_no
    asks: ["legally authorized to work"]
  work_auth.sponsorship_future:
    answer: "Yes"
    kind: yes_no
    asks: ["now or in the future"]
"""
CHECKLIST = """# SYNTHETIC test data
version: 1
items:
  - id: websites_linkedin_github_only
    rule: The Websites field holds only the LinkedIn and GitHub profile links.
    level: format
"""
FIELDS = (ReadField(id="p1.1", question="First Name", origin="control", control="text", value="Sam", required=True),)
FINAL = PageState(actions=("Submit application",))  # the last page still shows its submit button


def write_sheet(data_dir: Path, answers: str = ANSWERS, checklist: str = CHECKLIST) -> None:
    folder = Path(data_dir) / "applicant"
    (folder / "answers.yaml").write_text(answers, encoding="utf-8")
    (folder / "checklist.yaml").write_text(checklist, encoding="utf-8")


def _line(*blocks, kind="assistant") -> str:
    if kind == "assistant":
        return json.dumps({"type": "assistant", "message": {"content": list(blocks)}})
    return json.dumps({"type": "user", "message": {"role": "user", "content": list(blocks)}})


class FormFillFake:
    """The applying Chrome and the filling agent of the form-fill jobs of an apply step. The agent's outcome comes
    from `box.apply_runner`, so a FakeRunner's canned outcomes and its `calls` cover both kinds of job; the job's tab
    opens on its own site (unless the job is in `no_tab`), and its last page reads back `fields` (or fails to, for
    the jobs in `unreadable`). `state` is the last
    page's state, `states` the state of particular jobs (`received` makes a page look submitted)."""

    running = True  # whether the applying Chrome already runs when a step starts

    def __init__(self, box, fields=FIELDS, state=FINAL, states=None, no_tab=(), personal=(), unreadable=()):
        self.box, self.fields, self.state = box, tuple(fields), state
        self.tab_states: dict[str, PageState] = {}  # what a glance at an open tab shows, by tab id (resume, G12)
        self.glances: list[str] = []
        self.states, self.no_tab, self.unreadable = states or {}, set(no_tab), set(unreadable)
        self.tabs = [{"id": f"P{n}", "type": "page", "url": url} for n, url in enumerate(personal)]
        self.tabs.append({"id": "T1", "type": "page", "url": "https://jobs.example.test/checking"})
        self.fills, self.reads = [], []

    def ensure_chrome(self) -> int:
        return synthetic_binding()

    def resume_chrome(self, generation):
        assert generation == "synthetic"
        return synthetic_binding()

    def targets(self) -> list[dict]:
        return [{"generation": "synthetic", **tab} for tab in self.tabs]

    def open_tabs(self) -> list[dict] | None:
        return self.targets() if self.running else None

    def fill(self, spec, **options):
        self.fills.append((spec, options))
        outcome = self.box.apply_runner(spec)  # may raise, as a broken runner does
        url = spec.resume_url if spec.resume_tab else f"{spec.url}/apply"
        navigate = {
            "type": "tool_use",
            "id": "t",
            "name": "mcp__playwright__browser_snapshot" if spec.resume_tab else "mcp__playwright__browser_navigate",
            "input": {} if spec.resume_tab else {"url": url},
        }
        answer = {
            "type": "tool_result",
            "tool_use_id": "t",
            "content": [{"type": "text", "text": f"- Page URL: {url}"}],
        }
        lines = [_line(navigate), _line(answer, kind="user")]
        log = options["log_path"]
        log.parent.mkdir(parents=True, exist_ok=True)
        log.write_text("".join(options["mask"](line + "\n") for line in lines), encoding="utf-8")
        if outcome.status != "pending" and spec.job_id not in self.no_tab and not spec.resume_tab:
            self.tabs.append({"id": f"N{len(self.fills)}-{spec.job_id}", "type": "page", "url": url})  # a new id
        notes, sites, emails = list(outcome.notes), list(outcome.other_sites), list(outcome.emails)
        return apply_bridge.ApplyOutcome(
            outcome.status, outcome.reason, notes, sites, emails, str(log), chrome=list(outcome.chrome)
        )

    def tab_state(self, target) -> PageState:
        self.glances.append(target["id"])
        return self.tab_states.get(target["id"], PageState(actions=("Continue",)))

    def read(self, target, out_dir, redactor, sheet=None):
        self.reads.append(target)
        if target["id"].split("-", 1)[1] in self.unreadable:
            raise readback.ReadbackError("the page could not be read")
        out_dir.mkdir(parents=True, exist_ok=True)
        dumped = [field.model_dump(mode="json") for field in self.fields]
        (out_dir / "readback.json").write_text(json.dumps(redactor.mask_json(dumped)), encoding="utf-8")
        return readback.FinalPage(self.fields, self.states.get(target["id"].split("-", 1)[1], self.state))


def synthetic_binding():
    return BrowserBinding(
        root="/synthetic",
        profile="/synthetic/browser/profile",
        generation="synthetic",
        pid=123,
        started="synthetic",
        endpoint="ws://127.0.0.1:43123/devtools/browser/synthetic",
        owner_pid=456,
        owner_started="synthetic-owner",
        db_path="/synthetic/state.db",
    )


DAY = "2026-10-14"

US = ["location.us.austin"]

PROFILE = {  # ApplyPilot's profile format, synthetic values
    "personal": {
        "full_name": "Sam Example",
        "preferred_name": "Sam",
        "email": "sam.synthetic@example.test",
        "password": "synthetic-password-1",
        "phone": "555-0100",
        "address": "1 Synthetic Way",
        "city": "Austin",
        "province_state": "TX",
        "country": "United States",
        "postal_code": "00000",
    },
    "work_authorization": {"legally_authorized_to_work": "Yes", "require_sponsorship": "No"},
    "compensation": {"salary_expectation": "150000", "salary_currency": "USD"},
    "experience": {"years_of_experience_total": "2", "target_role": "ML engineer"},
    "skills_boundary": {"languages": ["Python"]},
    "resume_facts": {},
    "eeo_voluntary": {},
}

SECRETS = ("sam.synthetic@example.test", "synthetic-password-1", "555-0100", "1 Synthetic Way")

RESUME = "Sam Example. Built ranking models for 12 products; AUC rose from 0.650 to 0.671. Graduating March 2027."


def letter(extra: str = "", words: int = 300) -> str:
    """A letter that passes every check: starts with Dear, plain words, numbers only from the resume."""
    body = " ".join(["I built ranking models and shipped them with the product team."] * (words // 10))
    return f"Dear Hiring Team,\n\n{body} {extra}\n\nAUC rose from 0.650 to 0.671 across 12 products.\n\nSam Example"


def write_applicant(data, careful=("Stripe",), skill_dir=None, read_dirs=(), **extra):
    folder = data / "applicant"
    (folder / "resumes").mkdir(parents=True)
    (folder / "profile.json").write_text(json.dumps(PROFILE), encoding="utf-8")
    for name in ("ml", "infra"):
        (folder / "resumes" / f"{name}.pdf").write_bytes(b"%PDF-1.4 synthetic")
        (folder / "resumes" / f"{name}.md").write_text(RESUME, encoding="utf-8")
    config = {
        "profile": "profile.json",
        "resumes": [
            {"id": "ml", "pdf": "resumes/ml.pdf", "text": "resumes/ml.md", "use_for": "ML roles"},
            {"id": "infra", "pdf": "resumes/infra.pdf", "text": "resumes/infra.md", "use_for": "Infra roles"},
        ],
        "careful_companies": list(careful),
    }
    if read_dirs:
        config["apply_agent_read"] = [str(d) for d in read_dirs]
    if skill_dir:
        config["cover_letter_skill"] = str(skill_dir)
        config["cover_letter_context"] = [str(skill_dir.parent / "facts.md")]
    config.update(extra)
    (folder / "applicant.yaml").write_text(yaml.safe_dump(config), encoding="utf-8")
    write_sheet(data)  # answers.yaml and checklist.yaml: the reviewed jobs go through the form-fill module


class FakeRunner:
    """Stands in for Chrome + Claude Code: records what it was asked to do and returns canned outcomes."""

    def __init__(self, outcomes=None):
        self.calls = []
        self.outcomes = outcomes or {}

    def __call__(self, spec):
        self.calls.append(spec)
        status, reason, notes = self.outcomes.get(
            spec.job_id, ("waiting" if spec.mode == "stop" else "applied", None, [])
        )
        return apply_bridge.ApplyOutcome(status=status, reason=reason, notes=notes, other_sites=[], emails=[], log=None)


def application_box(tmp_path, *, config=None):
    """Run batches synchronously using synthetic browser, runner and PDF output."""
    box = make_box(tmp_path, config=config)
    box.apply_runner = FakeRunner()
    box.form_fill_runner = FormFillFake(box)  # reviewed and careful jobs: the form-fill module, outcomes from above
    box.letter_renderer = lambda text, pdf_path, name, day: pdf_path.write_bytes(b"%PDF-1.4 letter")
    box.apply_in_background = False
    return box


@pytest.fixture
def box(tmp_path):
    return application_box(tmp_path)


def add_jobs(box, companies):
    for n, company in enumerate(companies):
        job_id = f"j{n:02d}"
        box.store.add_job(
            Job(
                id=job_id,
                title=f"ML Engineer {n}",
                company=company,
                url=f"https://jobs.example.test/{job_id}",
                description="SYNTHETIC posting. Our team serves 40 markets.",
                tags=[],
            )
        )
        box.store.set_job_tags(job_id, ["role.ml_engineering", *US])
    box.build_apply_list(DAY)
    return [f"j{n:02d}" for n in range(len(companies))]


def write_letters(box, job_ids, resume="ml"):
    for job_id in job_ids:
        assert box.save_cover_letter(job_id, resume, letter())["ok"]


def fake_claude(tmp_path, monkeypatch, script, *, gmail_ready=True):
    fake_browser_identity(monkeypatch)
    if gmail_ready:
        # Existing runner scenarios assume a working synthetic mailbox. Tests for
        # degraded startup opt out and use isolated nonexistent credential paths.
        monkeypatch.setattr(apply_bridge.gmail_setup, "status", lambda *a, **k: {"ready": True, "status": "ready"})
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    fake = bin_dir / "claude"
    fake.write_text(script, encoding="utf-8")
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}:{__import__('os').environ['PATH']}")
    monkeypatch.setenv("FAKE_ARGS", str(tmp_path / "args.json"))


def fake_browser_identity(monkeypatch):
    from intent_job_agent.browser import browser_session

    def verify_fake(binding, **kwargs):
        assert binding == synthetic_binding(), "Process-only tests must use the explicit synthetic binding"

    monkeypatch.setattr(browser_session, "validate_owner", verify_fake)
    monkeypatch.setattr(browser_session, "targets", lambda binding, **kwargs: verify_fake(binding) or [])
