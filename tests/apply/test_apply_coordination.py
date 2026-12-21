"""Synthetic jobs and local checkout only. No Orca, model, browser, mail or delivery."""

import asyncio
import json
from pathlib import Path

import pytest

from intent_job_agent.domain import InvariantError
from intent_job_agent.mcp_server import build_server
from intent_job_agent.tools.apply import applicants, forms
from intent_job_agent.tools.apply import resume as resume_tools
from intent_job_agent.tools.apply import session as session_tools
from intent_job_agent.tools.apply import status as status_tools
from tests.apply import fakes
from tests.apply.fakes import DAY, US, add_jobs
from tests.apply.scope import MLE, QUESTION, codes, scoped
from tests.materials import checkout
from tests.materials.checkout import configure, publish, switch
from tests.shortlist import postings

box = fakes.box
source = checkout.source


def test_scope_is_separate_and_temp_filters_are_strict(box):
    jobs = add_jobs(box, ["A", "B", "C"])
    box.store.set_job_tags(jobs[0], ["role.ml_engineering", "specialty.recsys", *US])
    normal = box.build_apply_list(day=DAY)
    path = Path(normal["files"]["json"])
    before = path.read_bytes()
    version = box.store.current_version()
    view = box.build_apply_list(day=DAY, criteria={**MLE, "exclude": ["specialty.推荐算法"]}, limit=1)
    assert view["pending"] == 2 and len(view["jobs"]) == 1
    assert view["criteria"]["exclude"] == ["specialty.recsys"]
    assert view["selection_id"] and view["next"]["selection_id"] == view["selection_id"]
    assert view["next"]["skill"] == "/apply" and view["next"]["stop_before_submit"]
    exported = json.loads(Path(view["files"]["json"]).read_text())
    assert [j["job_id"] for j in exported["jobs"]] == jobs[1:]
    assert path.read_bytes() == before and box.store.current_version() == version and not box.store.labels()
    assert not box.apply_runner.calls and not box.store.latest_apply_batch()
    for malformed in (
        {},
        {"require": ["role.missing"]},
        {**MLE, "exclude": ["location.us"]},
        {**MLE, "submit": True},
        {**MLE, "max_jobs": 0},
    ):
        with pytest.raises(InvariantError):
            box.build_apply_list(day=DAY, criteria=malformed)
    empty = box.build_apply_list(day=DAY, criteria={"require": ["role.data_science"]})
    assert empty["pending"] == 0 and empty["next"] is None


def test_selection_does_not_broaden_and_authority_is_separate(box, source):
    view = scoped(box)
    sid = view["selection_id"]
    assert view["pending"] == 2
    batch = box.prepare_apply_batch(selection_id=sid)
    assert batch["selection_id"] == sid
    assert [j["job_id"] for j in batch["jobs"]] == ["j00", "j01"]
    assert all(j["mode"] == "review" for j in batch["jobs"])
    assert "neon_target_unverified" in codes(batch["skydive"])
    assert "missing_letter" in codes(batch["skydive"])
    idle = box.apply_status(skydive=True)
    assert "neon_target_unverified" in codes(idle) and idle["selection_id"] == sid
    assert box.apply_status()["next"] is None
    for bad in ({"only": ["j02"]}, {"only": []}, {"day": "2000-01-01"}, {"size": -1}):
        with pytest.raises(InvariantError):
            box.prepare_apply_batch(selection_id=sid, **bad)
    with pytest.raises(InvariantError):
        box.prepare_apply_batch(selection_id="unknown")
    with pytest.raises(InvariantError):
        box.prepare_apply_batch(selection_id=sid, exclude=["j02"])
    explicit = box.prepare_apply_batch(selection_id=sid, only=["j00", "j01"], stop_before_submit=False)
    assert [j["mode"] for j in explicit["jobs"]] == ["submit", "careful"]
    box.store.set_job_tags("j00", ["role.backend_engineering", *US])
    with pytest.raises(InvariantError, match="selection_changed"):
        box.prepare_apply_batch(selection_id=sid, only=["j00"])
    assert "selection_changed" in codes(box.get_apply_setup(materials_only=True, selection_id=sid)["skydive"])
    assert not box.apply_runner.calls


def test_scoped_city_and_duplicate_links_cannot_escape_the_original_posting(box):
    postings.add(box, "acme-sf", "acme-sea", "acme-ny")
    filters = {"require": ["role.data_science", "role.ml_engineering", "location.us.seattle"]}
    view = box.build_apply_list(day=DAY, criteria=filters)
    (row,) = view["jobs"]
    assert row["job_id"] == "acme-sea" and not row["also"] and row["location"] == "us.seattle"
    box.build_apply_list(day=DAY)
    box.mark_applications(["acme-sf"], status="skipped")
    assert not box.build_apply_list(day=DAY, criteria=filters)["jobs"]


def test_default_mode_does_not_gain_an_open_question_gate(box, source):
    setup = box.get_apply_setup()
    assert codes(setup["skydive"]) == {"facts_pending"}
    configure(box, pending_facts=[])
    assert "skydive" not in box.get_apply_setup(materials_only=True)


def test_preflight_and_execution_fail_closed_even_after_mode_switch(box, source, monkeypatch):
    sid = scoped(box, clear=False)["selection_id"]

    def unexpected(*args, **kwargs):
        pytest.fail("No profile, connections or browser while blocked")

    monkeypatch.setattr(applicants, "profile_conflicts", unexpected)
    monkeypatch.setattr(session_tools, "open_browser", unexpected)
    monkeypatch.setattr(resume_tools, "open_tabs", unexpected)
    monkeypatch.setattr(forms, "checked_inputs", unexpected)
    status = box.get_apply_setup(materials_only=True, selection_id=sid)["skydive"]
    assert {"facts_pending", "neon_target_unverified"} <= codes(status)
    assert not status["neon"]["connected"] and not status["neon"]["sent"]
    assert (
        "sponsorship_future" in str(status) and "begin_immediately" in str(status) and "contact.location" in str(status)
    )
    with pytest.raises(InvariantError, match="sponsorship_future"):
        box.prepare_apply_batch(selection_id=sid)
    configure(box, pending_facts=[])
    assert not box.get_apply_setup()["can_start_web"]
    for batch in (box.prepare_apply_batch(selection_id=sid), box.prepare_apply_batch(DAY)):
        with pytest.raises(InvariantError, match="neon_target_unverified"):
            box.start_applying(batch["batch_id"], batch["summary"])
    with pytest.raises(InvariantError, match="neon_target_unverified"):
        box.prepare_resume(["j00"])
    with pytest.raises(InvariantError, match="neon_target_unverified"):
        box.resume_applying(["j00"], "unused")
    switch(box, "off")
    with pytest.raises(InvariantError, match="material_mode"):
        box.start_applying(batch["batch_id"], batch["summary"])
    with pytest.raises(InvariantError, match="material_mode"):
        box.prepare_apply_batch(selection_id=sid)
    assert not box.apply_runner.calls


def test_local_question_and_receipt_are_bound_but_never_accepted_or_sent(box, source):
    sid = scoped(box)["selection_id"]

    def preflight(question):
        return box.get_apply_setup(materials_only=True, selection_id=sid, handoff=question)["skydive"]

    result = preflight(QUESTION)
    handoff = result["handoff"]
    assert "neon_target_unverified" in codes(result) and not result["neon"]["connected"]
    req = handoff["request"]
    assert req["job_id"] == "j00" and req["question"] == QUESTION["question"]
    assert req["material_version"] == box.get_resume("general_mle")["material_version"]
    assert req["selection_id"] == sid and req["revision"]
    assert req["target"]["worktree"] == "current" and req["target"]["session"] == "new_background_chat"
    assert req["target"]["model"] == "claude-opus-5-5" and req["target"]["effort"] == "xhigh"
    assert req["target"]["materials_project"] == "resume-and-interview"
    assert "OBSOLETE" not in str(result) and "Synthetic note" not in str(result)
    reply = {"request_id": req["request_id"], "answer": "Synthetic reply."}
    checked = preflight({**QUESTION, "reply": reply})["handoff"]
    assert checked["reply_checked"] and not checked["usable"] and "Synthetic reply" not in str(checked)
    assert box.store.latest_apply_batch() is None and not box.apply_runner.calls
    for change in ({"job_id": "j01"}, {"question": "Different?"}, {"resume_id": "sde"}, {"max_chars": 10}):
        with pytest.raises(InvariantError, match="reply_mismatch"):
            preflight({**QUESTION, **change, "reply": reply})
    for changes in ({"answer": "z" * 81}, {"answer": "person@example.test"}, {"verified": True}):
        with pytest.raises(InvariantError):
            preflight({**QUESTION, "reply": {**reply, **changes}})
    for invalid in (
        {"ai_allowed": False},
        {"job_id": "j02"},
        {"question": "person@example.test"},
        {"kind": "other", "send": True},
        {"resume_id": "ml"},
    ):
        with pytest.raises(InvariantError) as error:
            preflight({**QUESTION, **invalid})
        assert "person@example.test" not in str(error.value)
    note = source / ".claude/resume-eval/style.md"
    note.write_text("Synthetic updated style")
    publish(source)
    with pytest.raises(InvariantError, match="reply_mismatch"):
        preflight({**QUESTION, "reply": reply})
    source.rename(source.with_name("missing"))
    failed = preflight(QUESTION)
    assert "source_unavailable" in codes(failed) and "handoff" not in failed


def test_skydive_feedback_is_actionable_and_has_no_free_text(box, monkeypatch):
    private = "untrusted page text person@example.test"
    raw = {
        "status": "done",
        "batch_id": "batch-abc",
        "phase": "rest",
        "error": private,
        "held": [{"job_id": "j00", "gate": "验证码", "todo": private, "batch_id": "batch-abc"}],
        "jobs": [
            {"job_id": "j01", "result": "maybe_submitted", "reason": private, "notes": [private]},
            {"job_id": "j02", "result": "failed", "reason": "arbitration"},
            {"job_id": "j03", "result": "failed", "reason": private},
            {"job_id": "j04", "result": "waiting", "mode": "careful"},
        ],
    }
    monkeypatch.setattr(status_tools, "status_snapshot", lambda box: raw)
    assert box.apply_status() == raw
    result = box.apply_status(skydive=True)
    assert private not in str(result)
    assert {"captcha", "maybe_submitted", "arbitration", "runner_failed", "manual_submit"} <= codes(result)
    assert all(b["action"] and b["owner"] == "skydive" and b["escalate_if"] for b in result["blockers"])
    assert not any(b.get("retry") for b in result["blockers"])
    raw.update(jobs=[], held=[], error=None, void=True)
    assert codes(box.apply_status(skydive=True)) == {"batch_void"}


def test_in_process_mcp_can_deliver_local_plan_without_execution(box, source):
    scoped(box, clear=False)
    server = build_server(box)

    async def local():
        async def call(name, **args):
            response = await server.call_tool(name, args)
            return json.loads(response.content[0].text)

        view = await call("build_apply_list", day=DAY, criteria=MLE)
        plan = await call("get_apply_setup", materials_only=True, selection_id=view["selection_id"], handoff=QUESTION)
        assert {"neon_target_unverified", "facts_pending"} <= codes(plan["skydive"])
        assert not plan["skydive"]["handoff"]["usable"]
        assert not box.apply_runner.calls

    asyncio.run(local())
