"""Synthetic: a fake material-source script and a fake agy run log in a
temporary folder. No real model, site, browser, mail or delivery."""

import json
import os
import stat

import pytest

from intent_job_agent import apply_bridge
from intent_job_agent.applications import apply_coordination, neon_channel
from intent_job_agent.domain import InvariantError
from intent_job_agent.tools.apply import runner_inputs
from tests.apply import fakes
from tests.apply.fakes import letter
from tests.apply.scope import QUESTION, codes, scoped
from tests.materials import checkout
from tests.materials.bank import CASES, HEADER, write_bank

box = fakes.box
source = checkout.source
ANSWER = "Synthetic answer about the role."

# Stands in for resume-and-interview's scripts/neon_open_answer.sh and the agy run it starts: the same files, and a
# run log in agy's format. FAKE_NEON bends one fact of the run.
FAKE = """#!/usr/bin/env python3
import json, os, pathlib, sys, uuid
d, tex = pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2])
logs = pathlib.Path(LOGS)
calls = logs.parent / "calls"
calls.write_text(str(int(calls.read_text()) + 1) if calls.exists() else "1")
bundle = "SYNTHETIC HEADER\\n\\n== REQUEST ==\\n\\n" + (d / "request.md").read_text()
bundle += "\\n\\n== RESUME ==\\n\\n" + tex.read_text() + "\\n"
(d / "bundle.md").write_text(bundle)
mode = os.environ.get("FAKE_NEON", "ok")
cid = str(uuid.uuid4())
size = len(bundle.rstrip("\\n").encode()) + (1 if mode == "other_prompt" else 0)
prior = "0f0f0f0f-0000-0000-0000-000000000000" if mode == "resumed" else ""
resolved = "gemini-4-carbon-high" if mode == "other_model" else "gemini-4-neon-xhigh"
(logs / f"cli-{cid}.log").write_text(
    f'I1217] Print mode: starting (promptLength={size}, model="gemini-4-neon", conversationID="{prior}")\\n'
    f'I1217 model_resolver.go:158] model alias "gemini-4-neon" resolved to "{resolved}"\\n'
    'I1217] Propagating selected model override to backend: label="Gemini 4 Neon (XHigh)"\\n'
    f"I1217 server.go:1555] Created conversation {cid} (backend=BACKEND_TYPE_UNSPECIFIED)\\n"
)
owner = "an employer detail" if mode == "needs_owner" else "none"
reply = f"1. ANSWER\\n\\n2. Words: 5\\n\\n3. Evidence: RESUME, line 1\\n\\n4. Needs owner: {owner}"
raw = {"conversation_id": cid, "status": "SUCCESS", "response": reply, "num_turns": 1}
(d / "neon_raw.json").write_text(json.dumps(raw))
receipt = {"model": "gemini-4-neon", "effort": "xhigh", "conversation_id": cid, "resume": str(tex), "problems": []}
(d / "receipt.json").write_text(json.dumps(receipt))
(d / "answer.md").write_text(reply + "\\n")
"""


def _executable(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    path.chmod(path.stat().st_mode | stat.S_IXUSR)


def _on_agy(box, **update):
    """The antigravity harness on Gemini 4 Neon (XHigh), whatever configs/default.yaml currently names."""
    settings = box.settings.open_answers
    target = settings.target.model_copy(update={"provider": "antigravity", "model": "Gemini 4 Neon", "effort": "xhigh"})
    neon = settings.neon.model_copy(
        update={"harness": "antigravity", "model": "gemini-4-neon", "effort": "xhigh"}
        | {"script": "scripts/neon_open_answer.sh"}
        | update
    )
    box.settings = box.settings.model_copy(
        update={"open_answers": settings.model_copy(update={"neon": neon, "target": target})}
    )


@pytest.fixture
def wired(box, source, tmp_path):
    """The channel wired with fakes: script in the material source, agy and its log folder in tmp."""
    logs = tmp_path / "agy" / "log"
    logs.mkdir(parents=True)
    _executable(tmp_path / "agy" / "agy", "#!/bin/sh\nexit 0\n")
    _executable(source / "scripts/neon_open_answer.sh", FAKE.replace("LOGS", repr(str(logs))).replace("ANSWER", ANSWER))
    _on_agy(box, agy=str(tmp_path / "agy" / "agy"), logs=str(logs))
    return tmp_path / "agy"


def calls(agy):
    path = agy / "calls"
    return int(path.read_text()) if path.exists() else 0


def test_unwired_channel_names_what_is_missing_and_still_blocks(box, source, tmp_path):
    sid = scoped(box)["selection_id"]
    _on_agy(box, agy=str(tmp_path / "none"), logs=str(tmp_path / "none"))
    status = box.get_apply_setup(materials_only=True, selection_id=sid)["skydive"]
    assert "neon_target_unverified" in codes(status) and not status["can_execute"]
    assert not status["neon"]["connected"] and set(status["neon"]["problems"]) == {"script", "agy", "agy_logs"}
    with pytest.raises(InvariantError, match="neon_target_unverified"):
        box.ask_open_question(sid, QUESTION)
    with pytest.raises(InvariantError, match="neon_target_unverified: .*script"):
        runner_inputs.check_batch_source(box, {"material_mode": "qianqian"})


def test_wired_channel_connects_verifies_the_receipt_and_feeds_the_runner(box, source, wired):
    sid = scoped(box)["selection_id"]
    status = box.get_apply_setup(materials_only=True, selection_id=sid)["skydive"]
    assert status["neon"]["connected"] and "neon_target_unverified" not in codes(status) and status["can_execute"]
    assert status["neon"]["label"] == "Gemini 4 Neon (XHigh)" and not status["neon"]["sent"]
    runner_inputs.check_batch_source(box, {"material_mode": "qianqian"})  # no longer refuses every job of the batch
    result = box.ask_open_question(sid, QUESTION)
    assert result["status"] == "verified" and result["model"] == "Gemini 4 Neon (XHigh)"
    assert ANSWER not in json.dumps(result) and calls(wired) == 1
    kept = json.loads((box.data_dir / "open-answers/neon/j00").glob("*/verified.json").__next__().read_text())
    assert kept["answer"] == ANSWER and kept["question"] == QUESTION["question"]
    assert kept["model"] == "gemini-4-neon-xhigh" and kept["prompt_bytes"] > 0
    assert box.ask_open_question(sid, QUESTION)["request_id"] == result["request_id"] and calls(wired) == 1

    version = box.get_resume("general_mle")["material_version"]
    assert box.save_cover_letter("j00", "general_mle", letter(), material_version=version)["ok"]
    spec = runner_inputs.application_spec(box, "j00", "stop")
    assert spec.open_answers == ((QUESTION["question"], ANSWER),)
    prompt = apply_bridge.build_prompt(spec, box.data_dir, box.settings, box.files.load_applicant().profile)
    assert apply_bridge.NEON_OPEN_ANSWERS in prompt and apply_bridge.OPEN_ANSWERS not in prompt
    assert f"Q1: {QUESTION['question']}\nA1: {ANSWER}" in prompt


def test_answers_belong_to_the_materials_they_were_written_with(box, source, wired):
    sid = scoped(box)["selection_id"]
    box.ask_open_question(sid, QUESTION)
    folder = box.data_dir / "open-answers/neon"
    applicant = box.files.load_applicant()
    resume = applicant.resume_for("j00", "general_mle")
    current = dict(resume_id="general_mle", revision=applicant.source.head)
    version = applicant.version(resume)
    assert neon_channel.job_answers(folder, "j00", **current, material_version=version)
    assert not neon_channel.job_answers(folder, "j00", **current, material_version="0" * 64)
    assert not neon_channel.job_answers(folder, "j01", **current, material_version=version)
    other = applicant.resume_for("j00", "sde")
    assert neon_channel.for_job(box.data_dir, box.settings.open_answers, applicant, "j00", other) == ()


@pytest.mark.parametrize(
    "mode, code",
    [
        ("other_model", "neon_receipt_unverified"),
        ("resumed", "neon_receipt_unverified"),
        ("other_prompt", "reply_mismatch"),
    ],
)
def test_a_run_that_does_not_prove_itself_is_never_kept(box, source, wired, monkeypatch, mode, code):
    sid = scoped(box)["selection_id"]
    monkeypatch.setenv("FAKE_NEON", mode)
    with pytest.raises(InvariantError, match=code):
        box.ask_open_question(sid, QUESTION)
    assert not list((box.data_dir / "open-answers/neon").glob("*/*/verified.json"))
    monkeypatch.setenv("FAKE_NEON", "ok")  # a retry sends again; the failed attempt is not reused
    assert box.ask_open_question(sid, QUESTION)["status"] == "verified" and calls(wired) == 2


def test_what_neon_says_needs_the_owner_waits_for_their_actual_reply(box, source, wired, monkeypatch):
    sid = scoped(box)["selection_id"]
    applicant = box.files.load_applicant()
    resume = applicant.resume_for("j00", "general_mle")

    def used():
        return neon_channel.for_job(box.data_dir, box.settings.open_answers, applicant, "j00", resume)

    with pytest.raises(InvariantError, match="neon_not_asked"):
        box.ask_open_question(sid, QUESTION, user_report="Synthetic message 1")
    monkeypatch.setenv("FAKE_NEON", "needs_owner")
    first = box.ask_open_question(sid, QUESTION)
    assert first["status"] == "needs_owner" and first["answer"] == ANSWER
    assert "an employer detail" in first["needs_owner"] and used() == ()
    assert box.ask_open_question(sid, QUESTION)["status"] == "needs_owner" and calls(wired) == 1  # kept, not resent
    with pytest.raises(InvariantError, match="invalid_confirmation"):
        box.ask_open_question(sid, QUESTION, user_text="Synthetic own words.")
    with pytest.raises(InvariantError, match="invalid_reply"):
        box.ask_open_question(sid, QUESTION, user_report="Synthetic message 2", user_text="z" * 81)
    assert used() == ()
    confirmed = box.ask_open_question(sid, QUESTION, user_report="Synthetic message 2: use it as it is")
    assert confirmed["status"] == "verified" and "answer" not in confirmed
    assert used() == ((QUESTION["question"], ANSWER),)
    box.ask_open_question(sid, QUESTION, user_report="Synthetic message 3", user_text="Synthetic own words.")
    assert used() == ((QUESTION["question"], "Synthetic own words."),) and calls(wired) == 1


def test_tampered_receipts_and_refused_questions(box, source, wired):
    sid = scoped(box)["selection_id"]
    for refused in ({"ai_allowed": False}, {"reply": {"request_id": "0" * 64, "answer": "x"}}, {"job_id": "j02"}):
        with pytest.raises(InvariantError):
            box.ask_open_question(sid, {**QUESTION, **refused})
    assert calls(wired) == 0
    request = box.get_apply_setup(materials_only=True, selection_id=sid, handoff=QUESTION)["skydive"]["handoff"]
    request = request["request"]
    box.ask_open_question(sid, QUESTION)
    (run,) = (box.data_dir / "open-answers/neon/j00").iterdir()
    tex = source / "final/general_mle.tex"
    (run / "verified.json").unlink()
    assert neon_channel.verify(box.settings.open_answers, run, request, tex)["answer"] == ANSWER
    receipt = json.loads((run / "receipt.json").read_text())
    (run / "receipt.json").write_text(json.dumps({**receipt, "effort": "high"}))
    with pytest.raises(InvariantError, match="neon_receipt_unverified"):
        neon_channel.verify(box.settings.open_answers, run, request, tex)
    (run / "receipt.json").write_text(json.dumps(receipt))
    with pytest.raises(InvariantError, match="reply_mismatch"):
        neon_channel.verify(box.settings.open_answers, run, {**request, "request_id": "f" * 64}, tex)
    with pytest.raises(InvariantError, match="invalid_reply"):
        neon_channel.verify(box.settings.open_answers, run, {**request, "max_chars": 5}, tex)
    for log in (wired / "log").iterdir():
        os.remove(log)
    with pytest.raises(InvariantError, match="neon_receipt_unverified"):
        neon_channel.verify(box.settings.open_answers, run, request, tex)


def test_a_stopped_open_question_is_actionable_feedback_without_its_text():
    private = "NOTE: OPEN_QUESTION: Why Synthetic Co? | limit: none | required"
    jobs = [{"job_id": "j00", "result": "failed", "reason": "open_question_pending", "notes": [private]}]
    view = apply_coordination.progress({"status": "done", "batch_id": "batch-x", "jobs": jobs})
    assert codes(view) == {"open_question_pending"} and "Why Synthetic" not in str(view)
    (item,) = view["blockers"]
    assert "ask_open_question" in item["action"] and item["job_id"] == "j00" and not item["retry"]
    rule = apply_bridge.NEON_OPEN_ANSWERS
    assert "RESULT:FAILED:open_question_pending" in rule and "never reuse one from elsewhere" in rule
    assert apply_bridge.verified_answers(()).endswith("(none for this job)")


def test_a_batch_runs_with_verified_answers_and_without_the_general_bank(box, source, wired):
    base = box.data_dir / "applicant/applicant.yaml"
    base.write_text(base.read_text(encoding="utf-8") + "open_answers: open_answers.yaml\n", encoding="utf-8")
    write_bank(box.data_dir / "applicant/open_answers.yaml", CASES["O1"]["bank"])
    assert (
        box.files.load_applicant().open_answers is not None
    )  # the bank is configured; Qianqian mode must leave it out
    sid = scoped(box)["selection_id"]
    box.ask_open_question(sid, QUESTION)
    version = box.get_resume("general_mle")["material_version"]
    for job in ("j00", "j01"):
        assert box.save_cover_letter(job, "general_mle", letter(), material_version=version)["ok"]
    batch = box.prepare_apply_batch(selection_id=sid)
    assert "neon_target_unverified" not in codes(batch["skydive"])
    box.start_applying(batch["batch_id"], batch["summary"])
    fills = {spec.job_id: (spec, options) for spec, options in box.form_fill_runner.fills}
    assert fills["j00"][0].open_answers == ((QUESTION["question"], ANSWER),)
    assert fills["j01"][0].open_answers == ()
    assert all(HEADER not in options["extra_prompt"] for _, options in fills.values())


def test_a_material_root_written_with_a_tilde_is_wired_too(box, source, wired, monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))  # materials.yaml as the applicant writes it: ~/<checkout>
    checkout.configure(box, root=f"~/{source.name}")
    sid = scoped(box)["selection_id"]
    status = box.get_apply_setup(materials_only=True, selection_id=sid)["skydive"]
    assert status["neon"]["connected"], status["neon"]["problems"]


# Stands in for the material source's script on the claude_code harness and the Claude Code run it starts: the same
# request files, Claude Code's print-mode result and a session transcript in its format. FAKE_CLAUDE bends one fact.
FAKE_CLAUDE = """#!/usr/bin/env python3
import json, os, pathlib, sys, uuid
d, tex = pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2])
store = pathlib.Path(TRANSCRIPTS)
calls = store.parent / "calls"
calls.write_text(str(int(calls.read_text()) + 1) if calls.exists() else "1")
assert os.environ["OPEN_ANSWER_HARNESS"] == "claude_code"
model, effort = os.environ["OPEN_ANSWER_MODEL"], os.environ["OPEN_ANSWER_EFFORT"]
bundle = "SYNTHETIC HEADER\\n\\n== REQUEST ==\\n\\n" + (d / "request.md").read_text()
bundle += "\\n\\n== RESUME ==\\n\\n" + tex.read_text() + "\\n"
(d / "bundle.md").write_text(bundle)
mode = os.environ.get("FAKE_CLAUDE", "ok")
sid = str(uuid.uuid4())
used = "claude-sonnet-5-5" if mode == "other_model" else model
level = "low" if mode == "other_effort" else effort
prompt = bundle.rstrip("\\n") + (" extra" if mode == "other_prompt" else "")
owner = "an employer detail" if mode == "needs_owner" else "none"
reply = f"1. SYNTHETIC_REPLY\\n\\n2. Words: 5\\n\\n3. Evidence: RESUME, line 1\\n\\n4. Needs owner: {owner}"
lines = [{"type": "queue-operation"}]
if mode == "resumed":
    earlier = {"role": "user", "content": "earlier"}
    lines.append({"type": "user", "parentUuid": None, "sessionId": sid, "message": earlier})
parent = "p0" if mode == "resumed" else None
lines.append({"type": "user", "parentUuid": parent, "sessionId": sid, "message": {"role": "user", "content": prompt}})
content = [{"type": "text", "text": reply}]
if mode == "tool_use":
    content.insert(0, {"type": "tool_use", "id": "t1", "name": "Read", "input": {}})
lines.append({"type": "assistant", "sessionId": sid, "effort": level, "message": {"model": used, "content": content}})
folder = store / "-synthetic-project"
folder.mkdir(parents=True, exist_ok=True)
(folder / f"{sid}.jsonl").write_text("".join(json.dumps(line) + "\\n" for line in lines))
raw = {"type": "result", "subtype": "success", "is_error": False, "session_id": sid, "num_turns": 1,
       "result": reply, "permission_denials": [],
       "modelUsage": {used: {"outputTokens": 9}, "claude-haiku-5-5": {"outputTokens": 3}}}  # haiku: the session title
(d / "claude_raw.json").write_text(json.dumps(raw))
receipt = {"harness": "claude_code", "model": model, "effort": effort, "session_id": sid, "resume": str(tex),
           "problems": []}
(d / "receipt.json").write_text(json.dumps(receipt))
(d / "answer.md").write_text(reply + "\\n")
"""

CLAUDE_MODEL = "claude-opus-5-5"


def _on_claude(box, **update):
    settings = box.settings.open_answers
    target = settings.target.model_copy(update={"provider": "claude_code", "model": CLAUDE_MODEL, "effort": "xhigh"})
    neon = settings.neon.model_copy(
        update={"harness": "claude_code", "model": CLAUDE_MODEL, "effort": "xhigh", "script": "scripts/open_answer.sh"}
        | update
    )
    box.settings = box.settings.model_copy(
        update={"open_answers": settings.model_copy(update={"neon": neon, "target": target})}
    )


@pytest.fixture
def claude_wired(box, source, tmp_path):
    """The channel on the claude_code harness, wired with fakes: script in the material source, claude and its
    transcript folder in tmp."""
    store = tmp_path / "claude" / "projects"
    store.mkdir(parents=True)
    _executable(tmp_path / "claude" / "claude", "#!/bin/sh\nexit 0\n")
    fake = FAKE_CLAUDE.replace("TRANSCRIPTS", repr(str(store))).replace("SYNTHETIC_REPLY", ANSWER)
    _executable(source / "scripts/open_answer.sh", fake)
    _on_claude(box, claude=str(tmp_path / "claude" / "claude"), transcripts=str(store))
    return tmp_path / "claude"


def test_the_harness_and_model_come_from_the_config(box, source, tmp_path):
    _on_claude(box, claude=str(tmp_path / "none"), transcripts=str(tmp_path / "none"))
    sid = scoped(box)["selection_id"]
    status = box.get_apply_setup(materials_only=True, selection_id=sid)["skydive"]
    assert not status["neon"]["connected"]
    assert set(status["neon"]["problems"]) == {"script", "claude", "claude_transcripts"}
    settings = box.settings.open_answers
    mismatched = settings.target.model_copy(update={"model": "claude-sonnet-5-5"})
    box.settings = box.settings.model_copy(update={"open_answers": settings.model_copy(update={"target": mismatched})})
    assert "target" in neon_channel.probe(box.settings.open_answers, source)["problems"]


def test_a_claude_code_run_is_verified_against_its_own_transcript(box, source, claude_wired):
    sid = scoped(box)["selection_id"]
    status = box.get_apply_setup(materials_only=True, selection_id=sid)["skydive"]
    assert status["neon"]["connected"], status["neon"]["problems"]
    assert status["neon"]["model"] == CLAUDE_MODEL and status["can_execute"]
    result = box.ask_open_question(sid, QUESTION)
    assert result["status"] == "verified" and CLAUDE_MODEL in result["model"] and calls(claude_wired) == 1
    kept = json.loads((box.data_dir / "open-answers/neon/j00").glob("*/verified.json").__next__().read_text())
    assert kept["answer"] == ANSWER and kept["model"] == CLAUDE_MODEL and kept["harness"] == "claude_code"
    assert kept["conversation_id"] == result["conversation_id"]
    applicant = box.files.load_applicant()
    resume = applicant.resume_for("j00", "general_mle")
    assert neon_channel.for_job(box.data_dir, box.settings.open_answers, applicant, "j00", resume) == (
        (QUESTION["question"], ANSWER),
    )


@pytest.mark.parametrize(
    "mode, code",
    [
        ("other_model", "neon_receipt_unverified"),
        ("other_effort", "neon_receipt_unverified"),
        ("tool_use", "neon_receipt_unverified"),
        ("resumed", "neon_receipt_unverified"),
        ("other_prompt", "reply_mismatch"),
    ],
)
def test_a_claude_code_run_that_does_not_prove_itself_is_never_kept(box, source, claude_wired, monkeypatch, mode, code):
    sid = scoped(box)["selection_id"]
    monkeypatch.setenv("FAKE_CLAUDE", mode)
    with pytest.raises(InvariantError, match=code):
        box.ask_open_question(sid, QUESTION)
    assert not list((box.data_dir / "open-answers/neon").glob("*/*/verified.json"))
    monkeypatch.setenv("FAKE_CLAUDE", "ok")
    assert box.ask_open_question(sid, QUESTION)["status"] == "verified" and calls(claude_wired) == 2


def test_claude_code_needs_owner_waits_too(box, source, claude_wired, monkeypatch):
    sid = scoped(box)["selection_id"]
    monkeypatch.setenv("FAKE_CLAUDE", "needs_owner")
    first = box.ask_open_question(sid, QUESTION)
    assert first["status"] == "needs_owner" and first["answer"] == ANSWER
    confirmed = box.ask_open_question(sid, QUESTION, user_report="Synthetic message 1: use it as it is")
    assert confirmed["status"] == "verified" and calls(claude_wired) == 1
