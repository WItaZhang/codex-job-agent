"""Build synthetic recorded pages and comparison inputs."""

from pathlib import Path

import yaml

from intent_job_agent.form_fill.inputs import load_answers
from intent_job_agent.form_fill.models import ReadField
from intent_job_agent.form_fill.recorder import Snapshot

ROOT = Path(__file__).resolve().parents[2]

FIXTURES = ROOT / "tests/fixtures/form_fill"

PROFILE_FIELDS = {"personal.full_name", "personal.email", "personal.phone", "personal.city", "personal.address"}

NAMES = {"name.first": {"answer": "Sam", "kind": "text"}, "name.last": {"answer": "Synthetic", "kind": "text"}}


def fixture(name: str) -> dict:
    data = yaml.safe_load((FIXTURES / name).read_text(encoding="utf-8"))
    assert data["synthetic"] is True
    return data


ERRORS = fixture("samples_fill_errors.yaml")


def load(tmp_path: Path, entries: dict) -> dict:
    path = tmp_path / "answers.yaml"
    path.write_text(yaml.safe_dump({"version": 1, "entries": {**NAMES, **entries}}, allow_unicode=True), "utf-8")
    return load_answers(path, PROFILE_FIELDS, {"relocation"})


def field(question: str, value: str, control: str = "text", options=(), n: int = 1) -> ReadField:
    origin = "review_text" if control == "review" else "control"
    return ReadField(id=f"p1.{n}", question=question, value=value, control=control, origin=origin, options=options)


def page(rows) -> tuple[ReadField, ...]:
    return tuple(field(q, v, c, n=n) for n, (q, v, c) in enumerate(rows, start=1))


URL = "https://jobs.example.test/acme/apply"


def f(question, value="", control="text", section="", occurrence=1, origin="control", required=False):
    return ReadField(
        id="p1.0",  # provisional; the recorder numbers fields
        question=question,
        origin=origin,
        control=control,
        value=value,
        section=section,
        occurrence=occurrence,
        required=required,
    )


def snap(*fields, marker=("My Information",), url=URL, tab="T1", at="2026-10-20T10:00:00"):
    return Snapshot(tab=tab, url=url, marker=tuple(marker), fields=tuple(fields), read_at=at)
