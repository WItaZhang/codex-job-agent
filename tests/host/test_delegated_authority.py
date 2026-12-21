"""synthetic records, fake runners, no application websites or private data."""

import asyncio
import importlib.util
import json
import tomllib

import pytest
import yaml

from intent_job_agent.applications import applicant
from intent_job_agent.config import Settings
from intent_job_agent.domain import InvariantError
from intent_job_agent.mcp_server import build_server
from intent_job_agent.tools import COMMIT_TOOLS, shortlist
from intent_job_agent.tools.apply import applicants, runner_inputs
from tests.apply import batches as scenarios
from tests.apply.batches import direct, ready
from tests.support import ROOT

box = scenarios.applicant_box


def autonomous(box):
    box.settings = box.settings.model_copy(update={"apply": box.settings.apply.model_copy(update={"review_first": 0})})


def change_list(box, names):
    path = box.data_dir / "applicant/applicant.yaml"
    data = yaml.safe_load(path.read_text())
    if names is None:
        data.pop("careful_companies")
    else:
        data["careful_companies"] = names
    path.write_text(yaml.safe_dump(data))


@pytest.mark.parametrize(
    "company,names,expected",
    [
        ("Stripe", ["Stripe, Inc."], True),
        ("Acme LLC", ["Acme Corporation"], True),
        ("ACME Research", ["Acme"], True),
        ("", [], True),
        ("Unknown", [], True),
        ("N/A", [], True),
        ("Beta", ["Acme"], False),
        ("Beta", [], False),
    ],
)
def test_conservative_company_matching(company, names, expected):
    assert applicant.careful(company, names) is expected


def test_shipped_default_is_autonomous():
    assert Settings.load(ROOT / "configs/default.yaml").apply.review_first == 0


def test_normal_and_retry_routes_do_not_require_review(box):
    autonomous(box)
    jobs = ready(box, ["Beta", "Stripe"])
    batch = box.prepare_apply_batch(only=jobs)
    assert [j["mode"] for j in batch["jobs"]] == ["submit", "careful"]
    box.start_applying(batch["batch_id"], batch["summary"])
    assert [(s.job_id, s.mode) for s in direct(box)] == [(jobs[0], "submit")]
    assert box.store.applications()[jobs[1]]["status"] == "waiting"


def test_explicit_fill_only_is_preserved(box):
    autonomous(box)
    jobs = ready(box, ["Beta"])
    batch = box.prepare_apply_batch(only=jobs, stop_before_submit=True)
    assert batch["jobs"][0]["mode"] == "review"
    box.start_applying(batch["batch_id"], batch["summary"])
    assert direct(box) == []


def test_list_added_after_preparation_is_checked_before_execution(box):
    autonomous(box)
    ready(box, ["Beta"])
    batch = box.prepare_apply_batch()
    change_list(box, ["Beta Inc."])
    box.start_applying(batch["batch_id"], batch["summary"])
    assert direct(box) == []
    assert box.store.applications()["j00"]["status"] == "waiting"


@pytest.mark.parametrize("stage", ["prepare", "start", "spec"])
def test_missing_list_fails_closed(box, stage):
    autonomous(box)
    ready(box, ["Beta"])
    batch = box.prepare_apply_batch()
    change_list(box, None)
    with pytest.raises(InvariantError, match="careful_companies"):
        if stage == "prepare":
            box.prepare_apply_batch()
        elif stage == "start":
            box.start_applying(batch["batch_id"], batch["summary"])
        else:
            runner_inputs.application_spec(box, "j00", "submit")
    assert direct(box) == []


def test_last_submit_guard_checks_current_company_list(box):
    autonomous(box)
    ready(box, ["Stripe"])
    with pytest.raises(InvariantError, match="protected"):
        runner_inputs.application_spec(box, "j00", "submit")


def test_restored_hold_does_not_trust_old_submit_mode(box):
    autonomous(box)
    ready(box, ["Beta"])
    batch = box.prepare_apply_batch()
    box.store.record_application_result(
        "j00",
        "held",
        "captcha",
        hold={
            "batch_id": batch["batch_id"],
            "phase": "rest",
            "n": 1,
            "mode": "submit",
            "via": "applypilot",
            "reason": "captcha",
            "note": "synthetic",
            "tab_id": None,
            "tab_url": None,
            "times": 1,
            "closed_by_runner": True,  # synthetic confirmed unattended close; reopening is permitted
        },
    )
    change_list(box, ["Beta"])
    plan = box.prepare_resume(["j00"])
    assert plan["jobs"][0]["mode"] == "careful"
    box.resume_applying(plan["job_ids"], plan["summary"])
    assert direct(box) == []


def test_authorization_source_and_project_permissions(box):
    decision = box.store.decisions()[-1]
    assert json.loads(decision["payload"])["approved_via"] == "delegated_coordinator"
    permissions = json.loads((ROOT / ".claude/settings.json").read_text())["permissions"]
    expected = {f"mcp__intent-agent__{name}" for name in COMMIT_TOOLS}
    assert expected <= set(permissions["allow"])
    assert not expected & set(permissions.get("ask", []))
    config = tomllib.loads((ROOT / ".codex/config.toml").read_text())
    assert all(
        config["mcp_servers"]["intent-agent"]["tools"][name]["approval_mode"] == "approve" for name in COMMIT_TOOLS
    )
    for tool in asyncio.run(build_server(box).list_tools()):
        assert not (tool.meta or {}).get("anthropic/requiresUserInteraction", False)


def test_codex_lock_identity_is_namespaced(monkeypatch):
    spec = importlib.util.spec_from_file_location("code_owner", ROOT / ".claude/hooks/code_owner.py")
    owner = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(owner)
    for key in ("CLAUDE_CODE_HOST_SESSION_ID", "CLAUDE_CODE_SESSION_ID"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("CODEX_THREAD_ID", "synthetic")
    assert owner.session_id() == "codex:synthetic"


@pytest.mark.parametrize("name", ["nan", "undefined", "Not disclosed", "Confidential Company"])
def test_placeholder_company_is_not_submittable(name):
    assert applicant.careful(name, [])


def test_company_tags_also_protect_a_named_listing(box):
    autonomous(box)
    ready(box, ["Beta"])
    job = box.store.job("j00")
    box.store.add_job(job.model_copy(update={"tags": [*job.tags, "company.stripe"]}))
    batch = box.prepare_apply_batch()
    assert batch["jobs"][0]["mode"] == "careful"


def official_board_evidence(box, job_id):
    job = box.store.job(job_id)
    box.store.add_job(
        job.model_copy(
            update={
                "source": "greenhouse",
                "board": "ziprecruiter",
                "attributes": {**job.attributes, "configured_company": job.company},
            }
        )
    )
    box.store.record_board_snapshot(
        "greenhouse", "ziprecruiter", [job.id for job in box.store.jobs() if job.source == "greenhouse"]
    )


@pytest.mark.parametrize("tag_source", ["raw", "effective", "merged"])
def test_official_board_evidence_keeps_company_tag_protection(box, tag_source):
    autonomous(box)
    jobs = ready(box, ["ZipRecruiter", "ZipRecruiter"] if tag_source == "merged" else ["ZipRecruiter"])
    for job_id in jobs:
        official_board_evidence(box, job_id)
    job = box.store.job(jobs[-1])
    if tag_source == "effective":
        box.store.set_effective_tags(job.id, [*job.tags, "company.stripe"], None)
    else:
        first = box.store.job(jobs[0])
        box.store.add_job(
            job.model_copy(update={"tags": [*job.tags, "company.stripe"], "url": first.url, "title": first.title})
        )
    batch = box.prepare_apply_batch()
    assert len(batch["jobs"]) == 1
    assert batch["jobs"][0]["mode"] == "careful"
    box.start_applying(batch["batch_id"], batch["summary"])
    assert direct(box) == []


def test_official_board_evidence_keeps_current_and_retained_company_lists(box):
    autonomous(box)
    ready(box, ["ZipRecruiter"])
    official_board_evidence(box, "j00")
    assert box.prepare_apply_batch()["jobs"][0]["mode"] == "submit"
    change_list(box, ["ZipRecruiter, Inc."])
    old = box.prepare_apply_batch()
    assert old["jobs"][0]["mode"] == "careful"
    change_list(box, [])
    assert box.prepare_apply_batch()["jobs"][0]["mode"] == "careful"
    assert applicants.submission_block(box, "j00")
    box.release_careful_companies(["ZipRecruiter"], "Synthetic user explicitly removes ZipRecruiter", actor="user")
    assert box.prepare_apply_batch()["jobs"][0]["mode"] == "submit"
    assert box.store.apply_batch(old["batch_id"])["jobs"][0]["mode"] == "careful"


def test_mid_step_list_change_skips_only_affected_job(box):
    autonomous(box)
    ready(box, ["Alpha", "Beta", "Gamma"])
    original = box.apply_runner

    def execute(spec):
        result = original(spec)
        if spec.job_id == "j00":
            change_list(box, ["Beta"])
        return result

    box.apply_runner = execute
    batch = box.prepare_apply_batch()
    box.start_applying(batch["batch_id"], batch["summary"])
    status = box.apply_status()
    assert status["status"] == "done"
    assert [(s.job_id, s.mode) for s in original.calls] == [("j00", "submit"), ("j02", "submit")]
    assert box.store.applications()["j01"]["status"] == "pending"
    assert next(j for j in status["jobs"] if j["job_id"] == "j01")["reason"] == "protection_changed"


def seed_hold(box, job_id, batch, n=1, mode="submit"):
    box.store.record_application_result(
        job_id,
        "held",
        "captcha",
        hold={
            "batch_id": batch["batch_id"],
            "phase": "rest",
            "n": n,
            "mode": mode,
            "via": "applypilot" if mode == "submit" else "form_fill",
            "reason": "captcha",
            "note": "synthetic",
            "tab_id": None,
            "tab_url": None,
            "times": 1,
            "closed_by_runner": True,  # test company protection after a confirmed code close
        },
    )


def test_mid_resume_list_change_keeps_hold_without_stale_resuming(box):
    autonomous(box)
    jobs = ready(box, ["Alpha", "Beta", "Gamma"])
    batch = box.prepare_apply_batch()
    for n, j in enumerate(jobs, 1):
        seed_hold(box, j, batch, n)
    original = box.apply_runner

    def execute(spec):
        result = original(spec)
        if spec.job_id == "j00":
            change_list(box, ["Beta"])
        return result

    box.apply_runner = execute
    plan = box.prepare_resume(jobs)
    box.resume_applying(plan["job_ids"], plan["summary"])
    assert box.apply_status()["status"] == "done"
    assert [s.job_id for s in original.calls] == ["j00", "j02"]
    hold = box.store.hold("j01")
    assert hold["resuming"] == 0 and hold["times"] == 1 and hold["reason"] == "captcha"


def test_coordinator_status_changes_do_not_claim_user_actions(box):
    autonomous(box)
    ready(box, ["Beta"])
    box.prepare_apply_batch()
    box.store.record_application_result("j00", "failed", "synthetic")
    before = box.store.apply_attempts()
    box.mark_applications(["j00"], "pending", actor="delegated_coordinator")
    assert box.store.apply_attempts() == before
    decision = box.store.decisions()[-1]
    assert json.loads(decision["payload"])["approved_via"] == "delegated_coordinator"
    with pytest.raises(InvariantError):
        box.mark_applications(["j00"], "applied", actor="delegated_coordinator")
    with pytest.raises(InvariantError):
        box.mark_applications(["j00"], "skipped", actor="delegated_coordinator")
    box.mark_applications(["j00"], "applied", actor="user", user_report="User explicitly reported submission")
    assert box.store.apply_attempts()[-1]["via"] == "user"


@pytest.mark.parametrize(
    "name",
    [
        "Stealth Startup",
        "Private",
        "Anonymous",
        "Company Confidential",
        "Hiring Company",
        "未公开",
        "某公司",
        "Global Confidential Employer",
    ],
)
def test_generic_unidentified_employers_stop(name):
    assert applicant.careful(name, [])


@pytest.mark.parametrize("name", ["Co", "Inc.", "LLC", "..."])
def test_suffix_only_protection_entry_reports_error(box, name):
    change_list(box, [name])
    with pytest.raises(InvariantError, match="must identify a company"):
        box.files.load_applicant()


def test_saved_protection_survives_list_deletion_and_new_retry(box):
    autonomous(box)
    jobs = ready(box, ["Stripe"])
    first = box.prepare_apply_batch()
    assert first["jobs"][0]["mode"] == "careful"
    change_list(box, [])
    retry = box.prepare_apply_batch(only=jobs)
    assert retry["jobs"][0]["mode"] == "careful"
    box.start_applying(retry["batch_id"], retry["summary"])
    assert direct(box) == []


def test_source_name_is_not_an_employer(box):
    autonomous(box)
    ready(box, ["Beta"])
    job = box.store.job("j00")
    box.store.add_job(job.model_copy(update={"company": job.source}))
    assert box.prepare_apply_batch()["jobs"][0]["mode"] == "careful"


def test_per_job_guards_never_recompute_whole_database_groups(box, monkeypatch):
    autonomous(box)
    ready(box, ["Beta"])

    def unexpected(*args):
        pytest.fail("per-job guard must not group/score the full database")

    monkeypatch.setattr(shortlist, "same_posting", unexpected)
    for _ in range(30):
        assert not applicants.submission_block(box, "j00")
        runner_inputs.application_spec(box, "j00", "submit")


def test_instructions_preserve_privacy_and_unrelated_discovery_guidance():
    from intent_job_agent.mcp_server import INSTRUCTIONS

    assert "Never ask for or show passwords, an SSN, card details or keys in chat." in INSTRUCTIONS
    assert "country_include" in INSTRUCTIONS and "list_backfill_jobs" in INSTRUCTIONS
    assert "agreement line first" in INSTRUCTIONS and "poll boards_status" in INSTRUCTIONS


@pytest.mark.parametrize("company,board", [("Talent.com", "Talent.com"), ("Indeed", "indeed")])
def test_aggregator_name_without_employer_is_protected(box, company, board):
    autonomous(box)
    ready(box, [company])
    job = box.store.job("j00")
    box.store.add_job(job.model_copy(update={"source": "jobspy", "board": board}))
    assert box.prepare_apply_batch()["jobs"][0]["mode"] == "careful"


def test_foreign_lock_cannot_be_claimed_or_released(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location("code_owner_test", ROOT / ".claude/hooks/code_owner.py")
    owner = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(owner)
    monkeypatch.setattr(owner, "session_id", lambda: "codex:synthetic")
    monkeypatch.setattr(owner, "git_paths", lambda directory: (tmp_path, tmp_path, tmp_path))
    lock = tmp_path / owner.LOCK_NAME
    lock.write_text("other-session\nother\n")
    assert owner.cli(["claim"]) == 1
    assert owner.cli(["release"]) == 1
    assert lock.read_text() == "other-session\nother\n"


def test_saved_company_aliases_protect_merged_listing(box):
    autonomous(box)
    ready(box, ["Beta", "Beta"])
    first, other = box.store.job("j00"), box.store.job("j01")
    # Same public application URL is existing deterministic duplicate evidence; no inferred company relation.
    box.store.add_job(
        other.model_copy(update={"url": first.url, "title": first.title, "tags": [*other.tags, "company.stripe"]})
    )
    batch = box.prepare_apply_batch()
    assert len(batch["jobs"]) == 1
    assert batch["jobs"][0]["mode"] == "careful"
    box.start_applying(batch["batch_id"], batch["summary"])
    assert direct(box) == []


def test_5000_jobs_30_applications_group_once_per_tool_call(box, monkeypatch):
    import time

    from tests.apply.fakes import add_jobs, write_letters

    autonomous(box)
    jobs = add_jobs(box, [f"Synthetic Employer {n}" for n in range(5000)])
    write_letters(box, jobs[:30])
    original = shortlist.apply_postings
    calls = []

    def counted(*args, **kwargs):
        calls.append(1)
        return original(*args, **kwargs)

    monkeypatch.setattr(shortlist, "apply_postings", counted)
    start = time.monotonic()
    batch = box.prepare_apply_batch(only=jobs[:30])
    preparation = time.monotonic() - start
    assert len(calls) == 1
    calls.clear()
    start = time.monotonic()
    box.start_applying(batch["batch_id"], batch["summary"])
    execution = time.monotonic() - start
    assert len(calls) == 1
    assert len(direct(box)) == 30
    print(f"Synthetic 5000 jobs / 30 applications: prepare={preparation:.3f}s start={execution:.3f}s; grouping=1+1")


def test_mid_resume_missing_list_preserves_all_remaining_holds(box):
    autonomous(box)
    jobs = ready(box, ["Alpha", "Beta", "Gamma"])
    batch = box.prepare_apply_batch()
    for n, job in enumerate(jobs, 1):
        seed_hold(box, job, batch, n)
    original = box.apply_runner

    def execute(spec):
        result = original(spec)
        change_list(box, None)
        return result

    box.apply_runner = execute
    plan = box.prepare_resume(jobs)
    box.resume_applying(plan["job_ids"], plan["summary"])
    assert box.apply_status()["status"] == "done"
    assert [spec.job_id for spec in original.calls] == ["j00"]
    for job in jobs[1:]:
        hold = box.store.hold(job)
        assert hold["resuming"] == 0 and hold["times"] == 1 and hold["reason"] == "captcha"


def test_retention_observes_list_before_any_company_enters_batch(box):
    autonomous(box)
    change_list(box, ["Stripe", "Acme"])
    box.files.load_applicant()  # first read, no batch or even job exists
    change_list(box, ["Stripe"])
    jobs = ready(box, ["Acme", "Beta"])
    assert box.prepare_apply_batch(only=[jobs[0]])["jobs"][0]["mode"] == "careful"
    assert applicants.submission_block(box, jobs[0])  # thread guard uses the same retained list


def test_unknown_company_and_conservative_matches_do_not_pollute_snapshot(box):
    autonomous(box)
    jobs = ready(box, ["", "Acme Corp", "Stripe Research", "Research"])
    job = box.store.job(jobs[0])
    box.store.add_job(job.model_copy(update={"tags": [*job.tags, "company.acme"]}))
    for _ in range(2):
        batch = box.prepare_apply_batch(only=jobs)
        assert [j["mode"] for j in batch["jobs"]] == ["careful", "submit", "careful", "submit"]
    assert box.store.protected_companies() == ["Stripe"]


def test_explicit_user_release_is_audited_and_allows_new_batch(box):
    autonomous(box)
    ready(box, ["Stripe"])
    old = box.prepare_apply_batch()
    change_list(box, ["Beta"])
    assert box.prepare_apply_batch()["jobs"][0]["mode"] == "careful"
    result = box.release_careful_companies(
        ["Stripe"], "User explicitly requests removing Stripe protection", actor="user"
    )
    assert result["released"] == ["Stripe"] and result["decision_id"]
    assert box.prepare_apply_batch()["jobs"][0]["mode"] == "submit"
    assert not applicants.submission_block(box, "j00")
    assert box.store.apply_batch(old["batch_id"])["jobs"][0]["mode"] == "careful"
    change_list(box, ["Stripe", "Beta"])
    assert applicants.submission_block(box, "j00")  # observed readdition restores protection


def test_release_requires_explicit_report_and_prior_config_removal(box):
    change_list(box, ["Stripe"])
    box.files.load_applicant()
    with pytest.raises(InvariantError):
        box.release_careful_companies(["Stripe"], "Remove Stripe", actor="user")
    change_list(box, [])
    with pytest.raises(InvariantError):
        box.release_careful_companies(["Stripe"], "", actor="user")
    with pytest.raises(InvariantError):
        box.release_careful_companies(["Stripe"], "Agent wants to progress", actor="delegated_coordinator")
    assert box.store.protected_companies() == ["Stripe"]


def test_thread_last_guard_retains_observed_then_deleted_company(box):
    autonomous(box)
    ready(box, ["Alpha", "Beta", "Gamma"])
    original = box.apply_runner

    def execute(spec):
        result = original(spec)
        if spec.job_id == "j00":
            change_list(box, ["Beta"])
            box.files.load_applicant()  # another successful observation while the batch is running
            change_list(box, [])
        return result

    box.apply_runner = execute
    batch = box.prepare_apply_batch()
    box.start_applying(batch["batch_id"], batch["summary"])
    assert box.apply_status()["status"] == "done"
    assert [s.job_id for s in original.calls] == ["j00", "j02"]
    assert box.store.applications()["j01"]["status"] == "pending"


def test_snapshot_is_exact_deduplicated_and_survives_reopening(box):
    from intent_job_agent.store import Store

    change_list(box, ["Stripe, Inc.", "Acme"])
    for _ in range(3):
        box.files.load_applicant()
    snapshots = [json.loads(d["payload"]) for d in box.store.decisions() if d["kind"] == "careful_companies_snapshot"]
    assert len(snapshots) == 1
    assert snapshots[0]["companies"] == ["Stripe, Inc.", "Acme"]
    reopened = Store(box.store.path, box.settings)
    try:
        assert reopened.protected_companies() == ["Stripe, Inc.", "Acme"]
    finally:
        reopened.db.close()


def test_release_not_exposed_to_scheduled_runs():
    from intent_job_agent.tools import SCHEDULED_TOOLS, TOOL_TIERS

    assert TOOL_TIERS["release_careful_companies"] == "prepare"
    assert "release_careful_companies" not in SCHEDULED_TOOLS


def test_current_observed_list_wins_over_a_concurrent_stale_release(box):
    change_list(box, ["Stripe"])
    box.files.load_applicant()
    # Synthetic interleaving: a release based on an earlier empty file commits after readdition was observed.
    box.store.record_decision(
        None,
        "careful_companies_release",
        {
            "companies": ["Stripe"],
            "actor": "user",
            "user_report": "Earlier explicit request, before readdition",
            "evidence_authenticated": False,
        },
    )
    assert box.files.load_applicant().careful_companies == ["Stripe"]
    change_list(box, [])
    assert box.files.load_applicant().careful_companies == ["Stripe"]
