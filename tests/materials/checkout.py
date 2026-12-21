"""Build a synthetic, local-only Git checkout of application materials."""

import json
import subprocess

import pytest
import yaml

from intent_job_agent import materials
from tests.apply.fakes import RESUME, write_applicant

DIRECTIONS = ("agent_development", "general_mle", "rec_algorithm", "risk_control", "sde", "strategy_pm")


def git(root, *args):
    return subprocess.check_output(
        ["git", "-C", str(root), *args],
        text=True,
        env={
            "PATH": "/usr/bin:/bin:/opt/homebrew/bin",
            "HOME": str(root.parent),
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_AUTHOR_NAME": "Synthetic",
            "GIT_COMMITTER_NAME": "Synthetic",
            "GIT_AUTHOR_EMAIL": "robot@example.test",
            "GIT_COMMITTER_EMAIL": "robot@example.test",
        },
    ).strip()


def publish(root):
    git(root, "add", "final", ".claude/resume-eval")
    git(root, "commit", "-qm", "Publish synthetic pairs")


@pytest.fixture
def source(box, tmp_path, monkeypatch):
    root = tmp_path / "synthetic-source"
    final, rules = root / "final", root / ".claude/resume-eval"
    final.mkdir(parents=True)
    (rules / "roles").mkdir(parents=True)
    (root / "interview").mkdir()
    (root / "interview/project.md").write_text("Synthetic note, discovery only.")
    (root / "interview/unlisted.md").write_text("Unlisted note")
    directions = {}
    for key in DIRECTIONS:
        directions[key] = {"label": f"Role {key}", "role": key, "sections": {}}
        (rules / "roles" / f"{key}.md").write_text(f"Role {key}")
        (final / f"{key}.pdf").write_bytes(b"%PDF-1.4 " + (RESUME + key).encode())
        (final / f"{key}.tex").write_text("Synthetic tex " + key)
    (rules / "directions.json").write_text(json.dumps(directions))
    (rules / "style.md").write_text("Concise synthetic style")
    (rules / "rubric.md").write_text("Synthetic rubric")
    (rules / "approved_numbers.txt").write_text("12")
    git(root, "init", "-q", "-b", "primary")
    publish(root)
    (final / "other.pdf").write_bytes(b"unconfirmed alias")
    folder = box.data_dir / "applicant"
    skill = tmp_path / "old" / "skill"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text("OBSOLETE skill")
    (skill.parent / "facts.md").write_text("OBSOLETE facts")
    write_applicant(box.data_dir, skill_dir=skill, read_dirs=[skill.parent])
    (folder / "materials.yaml").write_text(
        yaml.safe_dump(
            {
                "mode": "default",
                "root": str(root),
                "branch": "primary",
                "interview": ["project.md"],
                "pending_facts": ["sponsorship", "availability", "location"],
            }
        )
    )
    monkeypatch.setattr(materials, "pdf_text", lambda body, settings: body.decode().removeprefix("%PDF-1.4 "))
    return root


def switch(box, action):
    return materials.switch(box.data_dir / "applicant", box.settings, action)


def configure(box, **updates):
    path = box.data_dir / "applicant/materials.yaml"
    cfg = yaml.safe_load(path.read_text())
    path.write_text(yaml.safe_dump({**cfg, **updates}))
