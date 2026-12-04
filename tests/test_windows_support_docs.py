"""Issue #1, the documentation assumptions: the docs, specs and /fetch-jobs skill state what Windows supports, that the
maintainer has not run the Windows-only tests, and how JobSpy query errors are reported. CI itself stays as the
publication guard in test_release_workflow.py allows (spec example 10)."""

from .conftest import ROOT

WINDOWS_TESTS = ("tests/test_discovery_start_failure.py", "tests/test_windows_process_identity.py")


def read(path: str) -> str:
    return (ROOT / path).read_text(encoding="utf-8")


def test_fetch_jobs_skill_reports_jobspy_query_errors():
    """Spec assumption: /fetch-jobs names the queries that failed, rate limits separately."""
    skill = read(".claude/skills/fetch-jobs/SKILL.md")
    assert "query_errors" in skill and "rate_limited" in skill


def test_docs_state_the_windows_scope():
    """Spec assumption: discovery identity has Windows-only tests the maintainer has not run (with the command to run
    them); host setup prerequisites come from a user report; apply and form filling are unsupported on Windows;
    JobSpy's own requests are untraced."""
    usage = read("docs/usage.md")
    for phrase in (*WINDOWS_TESTS, "还没有在 Windows 上运行过", "symlink", "投递和填表不支持 Windows", "query_errors"):
        assert phrase in usage, phrase
    assert "还没在 Windows 上运行过" in read("README.md")


def test_specs_record_the_windows_identity_and_query_errors():
    """Spec assumption: the module specs and their decision records carry the change."""
    assert "query_errors" in read("spec.md")
    decisions = read("spec.decisions.md")
    assert "## 决定 45" in decisions and "query_errors" in decisions.split("## 决定 45", 1)[1]
    assert "test_windows_process_identity.py" in read("specs/github-host-release.md")
    assert "issue #1" in read("specs/github-host-release.decisions.md")
