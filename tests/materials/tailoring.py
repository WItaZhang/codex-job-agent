"""Synthetic resume sources, evaluator responses and rendering programs."""

import json
import shutil
import subprocess
from pathlib import Path

import yaml

from intent_job_agent.domain import InvariantError, Job
from intent_job_agent.store import Store
from intent_job_agent.tools import Toolbox
from tests.support import ROOT, settings

FIXTURE = ROOT / "tests/fixtures/resume_tailor"

BASE_TEX = (FIXTURE / "base.tex").read_text(encoding="utf-8")

PROFILE = {  # ApplyPilot's profile format, synthetic values
    "personal": {
        "full_name": "Sam Example",
        "email": "sam.synthetic@example.test",
        "password": "synthetic-password-1",
        "phone": "555-0100",
        "city": "Austin",
        "country": "United States",
    },
    "work_authorization": {},
    "compensation": {},
    "experience": {},
    "skills_boundary": {},
    "resume_facts": {},
    "eeo_voluntary": {},
}

DIMENSIONS = ["role_focus", "transferability", "tech_purpose", "language", "appeal", "format"]

JD = "We need an ML engineer who ships ranking models and measures them online."


def evaluation(scores=(4, 4, 4, 4, 4, 4), issues=()):
    return {
        "scores": {d: {"score": s, "reason": "synthetic reason"} for d, s in zip(DIMENSIONS, scores, strict=True)},
        "issues": [
            {"id": f"I{n}", "location": "Northwind 1", "severity": sev, "problem": "p", "suggestion": "s"}
            for n, sev in enumerate(issues, 1)
        ],
    }


class FakePrograms:
    """tectonic + poppler stand-in: a page per \\newpage, the PDF is the tex itself so tests can read it back."""

    def __init__(self):
        self.compiled = []

    def compile(self, tex: str, pdf: Path) -> None:
        if "\\BROKEN" in tex:
            raise InvariantError("compile failed: synthetic error")
        self.compiled.append(tex)
        pdf.write_text(tex, encoding="utf-8")

    def pages(self, pdf: Path) -> int:
        return pdf.read_text(encoding="utf-8").count("\\newpage") + 1

    def first_page_png(self, pdf: Path, png: Path) -> None:
        png.write_bytes(b"\x89PNG synthetic")

    def text(self, pdf: Path) -> str:
        return pdf.read_text(encoding="utf-8")


class FakeClaude:
    """Stands in for the Claude CLI. Records each call with the files the evaluator could see, answers the
    isolation probe, then returns the queued evaluations."""

    def __init__(self, evaluations=(), probe="clean"):
        self.queue = list(evaluations)
        self.probe = probe
        self.calls = []

    def __call__(self, argv, cwd, env, timeout):
        cwd = Path(cwd)
        if argv[1:] == ["--version"]:
            return subprocess.CompletedProcess(argv, 0, "2.1.322 (Claude Code)\n", "")
        files = {str(p.relative_to(cwd)): p.read_bytes() for p in sorted(cwd.rglob("*")) if p.is_file()}
        self.calls.append({"argv": list(argv), "cwd": cwd, "env": dict(env), "files": files})
        message = argv[-1]
        if "Audit task" in message:  # the isolation probe
            tools = ["Read", "Bash"] if self.probe == "bash" else ["Read"]
            quote = (cwd.parent / "CLAUDE.md").read_text() if self.probe == "leak" else "environment"
            result = json.dumps({"blocks": [{"source": "env", "quote": quote}], "tools": tools, "canary_file": ""})
            return self._result(argv, result, cost=0.002)
        item = self.queue.pop(0)
        result = item if isinstance(item, str) else json.dumps(item)
        return self._result(argv, result, cost=0.05)

    @staticmethod
    def _result(argv, text, cost):
        out = {
            "type": "result",
            "is_error": False,
            "result": text,
            "total_cost_usd": cost,
            "usage": {
                "input_tokens": 10,
                "cache_read_input_tokens": 100,
                "cache_creation_input_tokens": 20,
                "output_tokens": 30,
            },
            "modelUsage": {"claude-opus-5-5": {}},
        }
        return subprocess.CompletedProcess(argv, 0, json.dumps(out), "")

    def evaluations(self):
        return [c for c in self.calls if "Audit task" not in c["argv"][-1]]


def write_applicant(data: Path, tailor=True, tex=True):
    folder = data / "applicant"
    (folder / "resumes").mkdir(parents=True)
    (folder / "profile.json").write_text(json.dumps(PROFILE), encoding="utf-8")
    (folder / "resumes" / "ml.pdf").write_bytes(b"%PDF-1.4 synthetic")
    (folder / "resumes" / "ml.md").write_text("Sam Example. Ranking models.", encoding="utf-8")
    (folder / "resumes" / "ml.tex").write_text(BASE_TEX, encoding="utf-8")
    resume = {"id": "ml", "pdf": "resumes/ml.pdf", "text": "resumes/ml.md", "use_for": "ML roles"}
    if tex:
        resume["tex"] = "resumes/ml.tex"
    plain = {"id": "plain", "pdf": "resumes/ml.pdf", "text": "resumes/ml.md", "use_for": "Anything"}
    config = {"profile": "profile.json", "resumes": [resume, plain], "careful_companies": []}
    if tailor:
        shutil.copytree(FIXTURE, folder / "tailor", ignore=shutil.ignore_patterns("base.tex"))
        config["resume_tailor"] = "tailor/resume_tailor.yaml"
    (folder / "applicant.yaml").write_text(yaml.safe_dump(config), encoding="utf-8")


def make_box(tmp_path, max_evaluations=12, host="auto", **applicant):
    data = tmp_path / "data"
    data.mkdir(parents=True)
    write_applicant(data, **applicant)
    claude = tmp_path / "bin" / "claude"
    claude.parent.mkdir(parents=True)
    claude.write_text("#!/bin/sh\nexit 1\n")
    claude.chmod(0o755)
    s = settings()
    rt = s.resume_tailor
    s = s.model_copy(
        update={
            "resume_tailor": rt.model_copy(
                update={
                    "max_evaluations_per_run": max_evaluations,
                    "evaluator": rt.evaluator.model_copy(update={"claude_bin": str(claude), "host": host}),
                }
            )
        }
    )
    box = Toolbox(s, Store(tmp_path / "agent.sqlite", s), data_dir=data)
    box.tailor_programs = FakePrograms()
    box.tailor_runner = FakeClaude()
    box.store.add_job(
        Job(
            id="j01",
            title="ML Engineer",
            company="Synthetic Co",
            url="https://jobs.example.test/j01",
            description=JD,
            source="greenhouse",
            tags=[],
        )
    )
    return box


def start(box, **kw):
    args = {"resume_id": "ml", "direction": "ml", "reason": "closest to ranking work", "job_id": "j01"}
    args.update(kw)
    return box.start_tailor_run(**args)


def run_dir(box, run_id) -> Path:
    return box.data_dir / box.settings.resume_tailor.dir / run_id


def use_base(box, tex: str, **personal):
    folder = box.data_dir / "applicant"
    (folder / "resumes" / "ml.tex").write_text(tex, encoding="utf-8")
    profile = json.loads((folder / "profile.json").read_text())
    profile["personal"].update(personal)
    (folder / "profile.json").write_text(json.dumps(profile), encoding="utf-8")
