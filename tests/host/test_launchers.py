"""Execute the shipped launcher commands in a moved synthetic checkout; never start a model."""

import ast
import inspect
import json
import os
import re
import subprocess
import tomllib
from pathlib import Path

import pytest

from intent_job_agent.tools import TOOL_TIERS, Toolbox

ROOT = Path(__file__).resolve().parents[2]


def launcher(host):
    if host == "claude":
        return json.loads((ROOT / ".mcp.json").read_text())["mcpServers"]["intent-agent"]
    return tomllib.loads((ROOT / ".codex/config.toml").read_text())["mcp_servers"]["intent-agent"]


@pytest.mark.parametrize("host", ["claude", "codex"])
@pytest.mark.parametrize("nested", [False, True])
def test_launcher_uses_checkout_root_and_locked_dependencies(tmp_path, host, nested):
    root = tmp_path / "synthetic moved checkout"
    root.mkdir()
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    cwd = root / "nested" if nested else root
    cwd.mkdir(exist_ok=True)
    binaries = tmp_path / "bin"
    binaries.mkdir()
    fake_uv = binaries / "uv"
    fake_uv.write_text('#!/bin/sh\nprintf "%s\\n" "$PWD" "$@"\n')
    fake_uv.chmod(0o700)
    config = launcher(host)
    result = subprocess.run(
        [config["command"], *config["args"]],
        cwd=cwd,
        env={"PATH": f"{binaries}:/usr/bin:/bin", "HOME": str(tmp_path)},
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == [
        os.path.realpath(root),
        "run",
        "--locked",
        "intent-job-agent-mcp",
        "--config",
        "configs/default.yaml",
    ]


def test_common_definitions_remain_relative_symlinks():
    for name, target in {
        "AGENTS.md": "CLAUDE.md",
        ".agents/skills": ".claude/skills",
        ".codex/agents/job-tagger.md": ".claude/agents/job-tagger.md",
        ".codex/agents/cover-letter-writer.md": ".claude/agents/cover-letter-writer.md",
    }.items():
        link = ROOT / name
        assert link.is_symlink()
        assert not Path(os.readlink(link)).is_absolute()
        assert link.resolve() == (ROOT / target).resolve()


def test_local_links_in_user_and_agent_guides_resolve():
    """A skill must still be able to follow every handoff after moving a guide or a workflow."""
    guides = [ROOT / name for name in ("README.md", "CONTRIBUTING.md", "CLAUDE.md")]
    for folder in ("docs", ".claude/skills", ".claude/agents"):
        guides.extend((ROOT / folder).rglob("*.md"))
    missing = []
    for guide in guides:
        for link in re.findall(r"\]\(([^)\s]+)\)", guide.read_text(encoding="utf-8")):
            target = link.partition("#")[0]
            if not target or ":" in target:
                continue
            path = (guide.parent / target).resolve()
            if not path.is_relative_to(ROOT) or not path.exists():
                missing.append((str(guide.relative_to(ROOT)), target))
    assert not missing


@pytest.mark.parametrize("skill", ["fetch-jobs", "apply"])
def test_network_handoff_uses_one_reachable_guide_and_real_tool_names(skill):
    """Neither entry may lose the pause check or the host's end-of-batch work."""
    guide = ROOT / "docs/network-experience.md"
    entry = ROOT / ".claude/skills" / skill / "SKILL.md"
    links = re.findall(r"\]\(([^)#]+)", entry.read_text())
    assert guide in {(entry.parent / link).resolve() for link in links}
    calls = set(re.findall(r"`([a-z_]+)\(", guide.read_text()))
    assert calls <= TOOL_TIERS.keys()
    assert {
        "network_history",
        "network_context",
        "resolve_network_pause",
        "dreaming_status",
        "prepare_dreaming",
        "complete_dreaming",
    } <= calls


@pytest.mark.parametrize("skill", ["today", "fetch-jobs", "apply-list", "apply"])
def test_skill_examples_use_supported_tool_arguments(skill):
    """A valid tool name alone won't catch an obsolete option in the agent's example."""
    root = ROOT / ".claude/skills" / skill
    for guide in root.rglob("*.md"):
        for call in re.findall(r"`([a-z_]+\([^`\n]*\))`", guide.read_text()):
            expr = ast.parse(call, mode="eval").body
            assert isinstance(expr, ast.Call) and isinstance(expr.func, ast.Name), call
            name = expr.func.id
            assert name in TOOL_TIERS, call
            signature = inspect.signature(getattr(Toolbox, name))
            signature.bind(None, *expr.args, **{arg.arg: arg.value for arg in expr.keywords})
