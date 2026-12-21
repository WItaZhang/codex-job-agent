"""Synthetic browser, runner events and files for filling a job application."""

import json

import pytest
import yaml

from intent_job_agent import apply_bridge
from intent_job_agent.form_fill import readback
from intent_job_agent.form_fill.models import PageState, ReadField
from intent_job_agent.form_fill.readback import ReadbackError
from intent_job_agent.store import Store
from intent_job_agent.tools import Toolbox
from tests.apply.fakes import synthetic_binding, write_applicant
from tests.support import BASE_INTENT, BASE_VOCAB, settings

RELOCATION = "Yes, anywhere in the United States."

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
  contact.phone:
    from_profile: personal.phone
    asks: ["mobile number"]
  work_auth.authorized_us:
    answer: "Yes"
    kind: yes_no
    asks: ["legally authorized to work", "authorized to work in the united states"]
  work_auth.sponsorship_future:
    answer: "Yes"
    kind: yes_no
    asks: ["now or in the future"]
  eeo.hispanic_latino:
    answer: Decline to self-identify
    accept: ["Prefer not to say"]
    otherwise: "No"
    kind: choice
    asks: ["hispanic or latino"]
  education.ms:
    kind: record
    school: Example State University
    aliases: ["ESU"]
    degree: Master of Science
    major: Data Science
    start: 2025-08
    end: 2027-05
    accept:
      degree: ["M.S.", "MS"]
  location.relocation:
    from_applicant: relocation
"""

CHECKLIST = """# SYNTHETIC test data
version: 1
items:
  - id: no_hard_breaks
    rule: Pasted resume or letter text has no line breaks in the middle of a sentence.
    level: format
  - id: open_answers_specific
    rule: Open answers are 2-3 sentences and name something specific about the job.
    level: format
"""

FIELDS = (  # what the fake browser "reads back"; the e-mail and phone are the synthetic profile's own
    ReadField(id="p1.1", question="First Name", origin="control", control="text", value="Sam", required=True),
    ReadField(id="p1.2", question="Email", origin="control", control="text", value="sam.synthetic@example.test"),
    ReadField(
        id="p1.3",
        question="Are you legally authorized | to work?",
        origin="control",
        control="radio",
        value="Yes",
        options=("Yes", "No"),
    ),
    ReadField(id="p1.4", question="Phone", origin="review_text", control="review", value="555-0100"),
)

LOG_SECRET_LINE = "Typed sam.synthetic@example.test and 555-0100 into the form."


def stream(*blocks, kind="assistant") -> str:
    if kind == "assistant":
        return json.dumps({"type": "assistant", "message": {"content": list(blocks)}})
    return json.dumps({"type": "user", "message": {"role": "user", "content": list(blocks)}})


def tool_use(name: str, **arguments) -> dict:
    return {"type": "tool_use", "id": "t", "name": f"mcp__playwright__{name}", "input": arguments}


def tool_result(text: str, as_blocks: bool = True) -> dict:
    content = [{"type": "text", "text": text}] if as_blocks else text
    return {"type": "tool_result", "tool_use_id": "t", "content": content}


BEFORE = PageState(actions=("Submit application",))  # the last page still shows its submit button


class FakeBrowser:
    """Stands in for the applying Chrome, the filling agent and the CDP read. It writes the run log through the
    mask it is given, as apply_bridge.run_application does."""

    def __init__(self, outcomes=None, fail=None, no_tab=(), events=(), move_tab=False, release=None, state=BEFORE):
        self.tabs = [
            {"id": "T0", "type": "page", "url": "https://mail.example.test/inbox"},
            {"id": "T1", "type": "page", "url": "https://jobs.example.test/checking"},
            {"id": "W1", "type": "service_worker", "url": "https://jobs.example.test/sw.js"},
        ]
        self.outcomes = outcomes or {}
        self.fail = fail or {}
        self.no_tab, self.events, self.move_tab, self.release = set(no_tab), list(events), move_tab, release
        self.state = state
        self.calls, self.reads, self.ensured = [], [], 0

    def ensure_chrome(self) -> int:
        self.ensured += 1
        return synthetic_binding()

    def targets(self) -> list[dict]:
        return [dict(tab) for tab in self.tabs]

    running = True  # whether the applying Chrome already runs when a run starts (open_tabs never starts it)

    def open_tabs(self) -> list[dict] | None:
        return self.targets() if self.running else None

    def fill(self, spec, **options):
        if self.release is not None:
            assert self.release.wait(5)
        self.calls.append((spec, options))
        if self.fail.get(spec.job_id) == "fill":
            raise RuntimeError("claude could not start")
        url = f"https://jobs.example.test/{spec.job_id}/apply"
        lines = [
            stream(tool_use("browser_tabs", action="new")),
            stream(tool_use("browser_navigate", url=url)),
            stream(tool_result(f"### Page state\n- Page URL: {url}/review\n- Page Title: Apply"), kind="user"),
            stream(*self.events) if self.events else None,
            stream({"type": "text", "text": LOG_SECRET_LINE}),
            json.dumps({"type": "result", "result": "RESULT:APPLIED"}),
        ]
        log = options["log_path"]
        log.parent.mkdir(parents=True, exist_ok=True)
        log.write_text("".join(options["mask"](line + "\n") for line in lines if line), encoding="utf-8")
        if spec.job_id not in self.no_tab:
            self.tabs.append({"id": f"N-{spec.job_id}", "type": "page", "url": f"{url}/review"})
        if self.move_tab:
            self.tabs[1]["url"] = "https://jobs.example.test/elsewhere"
        status, reason, notes = self.outcomes.get(
            spec.job_id, ("waiting", None, ["dry run; signed in as sam.synthetic@example.test"])
        )
        return apply_bridge.ApplyOutcome(status, reason, notes, [], [], str(log))

    def read(self, target, out_dir, redactor, sheet=None):
        self.reads.append(target)
        if self.fail.get(target["id"].removeprefix("N-")) == "read":
            raise ReadbackError("job tab not found in the browser")
        out_dir.mkdir(parents=True, exist_ok=True)
        dumped = [field.model_dump(mode="json") for field in FIELDS]
        (out_dir / "readback.json").write_text(json.dumps(redactor.mask_json(dumped)), encoding="utf-8")
        return readback.FinalPage(FIELDS, self.state)


def make_box(tmp_path) -> Toolbox:
    data = tmp_path / "data"
    data.mkdir()
    s = settings()
    box = Toolbox(s, Store(tmp_path / "agent.sqlite", s), data_dir=data)
    (data / "intent.yaml").write_text(
        yaml.safe_dump({"intent": {**BASE_INTENT, "location": {"us": {"level": "require"}}}, "vocabulary": BASE_VOCAB}),
        encoding="utf-8",
    )
    box.initialize_intent(str(data / "intent.yaml"))
    box.letter_renderer = lambda text, pdf_path, name, day: pdf_path.write_bytes(b"%PDF-1.4 letter")
    return box


def write_list(folder, jobs) -> str:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "list.yaml"
    path.write_text(yaml.safe_dump({"jobs": jobs}), encoding="utf-8")
    return str(path)


@pytest.fixture
def ff(tmp_path):
    """A toolbox with synthetic applicant files, answers, checklist and a two-job list (one cover letter, one
    without), and a fake browser that runs in the caller's thread."""
    box = make_box(tmp_path)
    write_applicant(box.data_dir, relocation=RELOCATION)
    applicant = box.data_dir / "applicant"
    (applicant / "answers.yaml").write_text(ANSWERS, encoding="utf-8")
    (applicant / "checklist.yaml").write_text(CHECKLIST, encoding="utf-8")
    lists = box.data_dir / "form-fill" / "lists"
    (lists / "letters").mkdir(parents=True)
    (lists / "letters" / "acme-ml-01.txt").write_text("Dear Hiring Team, SYNTHETIC letter.", encoding="utf-8")
    (lists / "letters" / "acme-ml-01.pdf").write_bytes(b"%PDF-1.4 synthetic")
    path = write_list(
        lists,
        [
            {
                "id": "acme-ml-01",
                "url": "https://jobs.example.test/acme-ml-01",
                "company": "Acme Robotics",
                "title": "ML Engineer",
                "resume": "ml",
                "cover_letter": "letters/acme-ml-01.txt",
            },
            {
                "id": "beta-ds-02",
                "url": "https://jobs.example.test/beta-ds-02",
                "company": "Beta Health",
                "title": "Data Scientist",
                "resume": "infra",
                "cover_letter": "none",
            },
        ],
    )
    box.form_fill_runner = FakeBrowser()
    box.form_fill_in_background = False
    return box, path


def recordings(box):
    return box.data_dir / box.settings.form_fill.dir / box.settings.form_fill.recordings_dir
