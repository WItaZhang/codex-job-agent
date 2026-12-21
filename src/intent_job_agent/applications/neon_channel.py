"""The verified open-question channel of Qianqian mode.

One question, one new headless conversation on the configured harness (open_answers.neon.harness): the material
source's own script bundles the request with the applicant's materials and asks the harness for the configured model
and effort without tools. An answer is kept only when the harness's own run record proves what happened: agy's run
log, or Claude Code's session transcript, shows a newly created conversation on the target model that received
exactly the bundle carrying this request's id. Nothing here touches a site.
"""

import datetime
import hashlib
import json
import os
import re
import subprocess
from pathlib import Path

from .. import materials
from ..config import OpenAnswers
from ..domain import InvariantError
from .apply_coordination import safe_text

VERIFIED = "verified.json"
_START = re.compile(r'Print mode: starting \(promptLength=(\d+), model="([^"]*)", conversationID="([^"]*)"\)')
_CREATED = re.compile(r"Created conversation ([0-9a-f-]+)")
_RESOLVED = re.compile(r'model alias "[^"]*" resolved to "([^"]*)"')
_LABEL = re.compile(r'model override to backend: label="([^"]*)"')


def _path(text: str, base: Path | None = None) -> Path:
    path = Path(text).expanduser()
    return path if path.is_absolute() or base is None else Path(base).expanduser() / path


# the harness's own reply, as the script saved it
_RAW = {"antigravity": "neon_raw.json", "claude_code": "claude_raw.json"}


def _agy(neon) -> bool:
    return neon.harness == "antigravity"


def _model(neon) -> str:
    """The model a verified run must show: agy's resolved one, or the one Claude Code answered with."""
    return neon.resolved if _agy(neon) else neon.model


def _label(neon) -> str:
    return neon.label if _agy(neon) else f"{neon.model} ({neon.effort}) via Claude Code"


def probe(settings: OpenAnswers, root: Path | None) -> dict:
    """Whether the channel is wired: the target names the configured harness, model and effort, and the script, the
    harness and the folder of its run records exist. Static only; every answer is proven separately by verify()."""
    neon, target = settings.neon, settings.target
    problems = []
    if target is None or target.provider != neon.harness or target.effort != neon.effort:
        problems.append("target")
    elif not (neon.label.startswith(f"{target.model} (") if _agy(neon) else target.model == neon.model):
        problems.append("target")
    if root is None:
        problems.append("material_source")
    elif not os.access(_path(neon.script, root), os.X_OK):
        problems.append("script")
    program, records = (neon.agy, neon.logs) if _agy(neon) else (neon.claude, neon.transcripts)
    name = "agy" if _agy(neon) else "claude"
    if not os.access(_path(program), os.X_OK):
        problems.append(name)
    if not _path(records).is_dir():
        problems.append(f"{name}_logs" if _agy(neon) else "claude_transcripts")
    return {"connected": not problems, "problems": problems, "model": _model(neon), "label": _label(neon)}


def request_text(request: dict, company: str, title: str) -> str:
    return "\n".join(
        [
            "# Open-answer request",
            "",
            f"- Request id: {request['request_id']}",
            f"- Company: {company}",
            f"- Role: {title}",
            f"- Question (verbatim): {json.dumps(request['question'], ensure_ascii=False)}",
            f"- Question type: {request['kind']}",
            f"- Length limit: {request['max_chars']} characters, including spaces",
            "- Resume submitted with this application: the RESUME section below.",
            "",
        ]
    )


def ask(
    settings: OpenAnswers,
    root: Path,
    request: dict,
    *,
    company: str,
    title: str,
    description: str,
    tex: Path,
    folder: Path,
) -> dict:
    """Send one bound request (apply_coordination.local_handoff) unless a verified answer to it exists already."""
    if (folder / VERIFIED).exists():
        return json.loads((folder / VERIFIED).read_text(encoding="utf-8"))
    if not probe(settings, root)["connected"]:
        raise InvariantError("neon_target_unverified: the channel is not wired")
    folder.mkdir(parents=True, exist_ok=True)
    for name in ("bundle.md", *_RAW.values(), "receipt.json", "answer.md"):
        (folder / name).unlink(missing_ok=True)  # an earlier, failed attempt never counts as this one's evidence
    (folder / "request.md").write_text(request_text(request, company, title), encoding="utf-8")
    (folder / "jd.md").write_text(description or "(no description)", encoding="utf-8")
    neon = settings.neon
    env = os.environ | {
        "OPEN_ANSWER_HARNESS": neon.harness,
        "OPEN_ANSWER_MODEL": neon.model,
        "OPEN_ANSWER_EFFORT": neon.effort,
        "OPEN_ANSWER_BIN": str(_path(neon.agy if _agy(neon) else neon.claude)),
    }
    try:
        subprocess.run(
            [str(_path(neon.script, root)), str(folder), str(tex)],
            cwd=root,
            env=env,
            capture_output=True,
            timeout=settings.neon.timeout_seconds,
            check=False,
        )
    except subprocess.TimeoutExpired:
        raise InvariantError("neon_timeout: no answer within the time limit") from None
    return verify(settings, folder, request, tex)


def _fail(code: str, why: str):
    raise InvariantError(f"{code}: {why}")


def _read_json(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        _fail("neon_receipt_invalid", f"{path.name} is missing or unreadable")


def _log_for(logs: Path, conversation: str) -> tuple[Path, str]:
    found = []
    for log in sorted(logs.glob("*.log")):
        text = log.read_text(encoding="utf-8", errors="replace")
        if f"Created conversation {conversation}" in text:
            found.append((log, text))
    if len(found) != 1:
        _fail("neon_receipt_unverified", "agy's run log for this conversation was not found exactly once")
    return found[0]


def answer_text(response: str) -> tuple[str, str | None]:
    """The paste-ready answer and what Neon says needs the owner (None: "none"; a reply without the line needs
    the owner too) of a reply in the script's format."""
    response = response.strip()
    answer = re.split(r"\n\s*(?:\d+\.\s*)?`?Words:", response)[0].strip()
    answer = re.sub(r"^\s*1\.\s*", "", answer)
    owner = re.search(r"Needs owner:`?\s*(.*)", response, re.S)
    text = owner.group(1).strip() if owner else "(no Needs owner line)"
    return answer, (None if text.strip("`*. ").lower() == "none" else text)


def _agy_run(neon, folder: Path, receipt: dict, tex: Path, bundle: str) -> tuple[str, Path, str]:
    """(conversation, log, reply) of an agy run, proven by agy's own run log."""
    raw = _read_json(folder / _RAW["antigravity"])
    conversation = raw.get("conversation_id")
    if raw.get("status") != "SUCCESS" or raw.get("denied_actions"):
        _fail("neon_failed", "the run did not succeed")
    if not conversation or receipt.get("conversation_id") != conversation or receipt.get("resume") != str(tex):
        _fail("neon_receipt_unverified", "receipt.json and the raw reply disagree")
    log, text = _log_for(_path(neon.logs), conversation)
    starts = _START.findall(text)
    if len(starts) != 1 or _CREATED.findall(text) != [conversation]:
        _fail("neon_receipt_unverified", "the log does not hold exactly one new conversation")
    length, model, resumed = starts[0]
    if resumed:
        _fail("neon_receipt_unverified", "the conversation was resumed, not new")
    if model != neon.model or set(_RESOLVED.findall(text)) != {neon.resolved}:
        _fail("neon_receipt_unverified", "agy resolved another model")
    if set(_LABEL.findall(text)) != {neon.label}:
        _fail("neon_receipt_unverified", "agy selected another model label")
    if int(length) != len(bundle.rstrip("\n").encode()):
        _fail("reply_mismatch", "agy received a prompt other than this bundle")
    return conversation, log, raw.get("response") or ""


def _prompt_text(content) -> str:
    if isinstance(content, list):
        return "".join(block.get("text", "") for block in content if isinstance(block, dict))
    return content if isinstance(content, str) else ""


def _claude_run(neon, folder: Path, receipt: dict, tex: Path, bundle: str) -> tuple[str, Path, str]:
    """(session, transcript, reply) of a Claude Code print-mode run, proven by its own session transcript: one new
    prompt that is exactly the bundle, every reply from the configured model at the configured effort, no tools."""
    raw = _read_json(folder / _RAW["claude_code"])
    session = raw.get("session_id")
    if raw.get("type") != "result" or raw.get("subtype") != "success" or raw.get("is_error"):
        _fail("neon_failed", "the run did not succeed")
    if raw.get("permission_denials"):
        _fail("neon_failed", "the run did not succeed")
    if not session or receipt.get("session_id") != session or receipt.get("resume") != str(tex):
        _fail("neon_receipt_unverified", "receipt.json and the raw reply disagree")
    # Claude Code also spends a little of a small model on side work such as the session title; the answer itself
    # is proven by the transcript below, where every reply must come from the configured model.
    if receipt.get("harness") != "claude_code" or neon.model not in (raw.get("modelUsage") or {}):
        _fail("neon_receipt_unverified", "Claude Code reports another harness or model")
    found = sorted(_path(neon.transcripts).glob(f"*/{session}.jsonl"))
    if len(found) != 1:
        _fail("neon_receipt_unverified", "Claude Code's transcript for this session was not found exactly once")
    try:
        entries = [json.loads(line) for line in found[0].read_text(encoding="utf-8").splitlines() if line.strip()]
    except (OSError, ValueError):
        _fail("neon_receipt_unverified", "Claude Code's transcript is unreadable")
    prompts = [e for e in entries if e.get("type") == "user"]
    replies = [e for e in entries if e.get("type") == "assistant"]
    if len(prompts) != 1 or prompts[0].get("parentUuid") is not None or not replies:
        _fail("neon_receipt_unverified", "the transcript does not hold exactly one new prompt and its reply")
    if any((e.get("message") or {}).get("model") != neon.model for e in replies):
        _fail("neon_receipt_unverified", "Claude Code answered with another model")
    if any(e.get("effort") != neon.effort for e in replies):
        _fail("neon_receipt_unverified", "Claude Code answered at another effort")
    blocks = [b for e in replies for b in (e.get("message") or {}).get("content") or [] if isinstance(b, dict)]
    if any(b.get("type") == "tool_use" for b in blocks):
        _fail("neon_receipt_unverified", "the run called a tool")
    if _prompt_text((prompts[0].get("message") or {}).get("content")) != bundle.rstrip("\n"):
        _fail("reply_mismatch", "Claude Code received a prompt other than this bundle")
    return session, found[0], raw.get("result") or ""


def verify(settings: OpenAnswers, folder: Path, request: dict, tex: Path) -> dict:
    """Check one run against its request and the harness's own run record; write and return verified.json, or
    raise."""
    neon = settings.neon
    receipt = _read_json(folder / "receipt.json")
    try:
        bundle = (folder / "bundle.md").read_text(encoding="utf-8")
        sent = (folder / "request.md").read_text(encoding="utf-8")
        resume = tex.read_text(encoding="utf-8")
    except OSError:
        _fail("neon_receipt_invalid", "the request, bundle or resume source is missing")
    if receipt.get("problems"):
        _fail("neon_failed", "the run did not succeed")
    if (receipt.get("model"), receipt.get("effort")) != (neon.model, neon.effort):
        _fail("neon_receipt_unverified", "receipt.json names another model or effort")
    bound = f"- Request id: {request['request_id']}\n" in sent  # the id hashes job, question, materials, target
    if not bound or json.dumps(request["question"], ensure_ascii=False) not in sent:
        _fail("reply_mismatch", "request.md is not this request")
    if sent not in bundle or resume not in bundle:
        _fail("reply_mismatch", "the bundle does not carry this request and resume")
    conversation, log, response = (_agy_run if _agy(neon) else _claude_run)(neon, folder, receipt, tex, bundle)
    prompt = bundle.rstrip("\n").encode()
    answer, owner = answer_text(response)
    if not answer or not safe_text(answer, request["max_chars"]):
        _fail("invalid_reply", "check length and remove sensitive content")
    result = {
        "request_id": request["request_id"],
        "job_id": request["job_id"],
        "resume_id": request["resume_id"],
        "revision": request["revision"],
        "material_version": request["material_version"],
        "question": request["question"],
        "kind": request["kind"],
        "answer": answer,
        "needs_owner": owner,  # set: used only once the applicant confirms (confirm())
        "confirmed": None,
        "conversation_id": conversation,
        "harness": neon.harness,
        "model": _model(neon),
        "label": _label(neon),
        "prompt_bytes": len(prompt),
        "bundle_sha256": hashlib.sha256(prompt).hexdigest(),
        "log": log.name,
        "verified_at": datetime.datetime.now(datetime.UTC).isoformat(timespec="seconds"),
    }
    (folder / VERIFIED).write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
    return result


def usable(item: dict) -> bool:
    return item.get("needs_owner") is None or bool(item.get("confirmed"))


def confirm(folder: Path, request: dict, user_report: str, user_text: str | None = None) -> dict:
    """The applicant's own answer to what Neon said needs them: they confirmed the answer as it is, or gave their
    own text, used verbatim. Only after an actual message of theirs; `user_report` locates it."""
    path = folder / VERIFIED
    if not path.exists():
        _fail("neon_not_asked", "ask the question first; there is nothing to confirm")
    if not user_report.strip():
        _fail("invalid_confirmation", "user_report must locate the applicant's actual message")
    item = json.loads(path.read_text(encoding="utf-8"))
    if item["request_id"] != request["request_id"]:
        _fail("reply_mismatch", "the confirmation is for another request")
    if user_text is not None:
        if not user_text.strip() or not safe_text(user_text.strip(), request["max_chars"]):
            _fail("invalid_reply", "check length and remove sensitive content")
        item["answer"], item["source"] = user_text.strip(), "user"
    now = datetime.datetime.now(datetime.UTC).isoformat(timespec="seconds")
    item["confirmed"] = {"actor": "user", "user_report": user_report.strip(), "at": now}
    path.write_text(json.dumps(item, ensure_ascii=False, indent=1), encoding="utf-8")
    return item


def job_answers(folder: Path, job_id: str, *, resume_id: str, revision: str, material_version: str) -> tuple:
    """The verified answers of one job for the resume and material version it is applied with now: (question,
    answer) pairs, newest first per question. Answers verified for other materials, and those waiting for the
    applicant's confirmation, are never used."""
    found: dict[str, tuple[str, str, str]] = {}
    for path in sorted((folder / job_id).glob(f"*/{VERIFIED}")):
        try:
            item = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        current = (item.get("resume_id"), item.get("revision"), item.get("material_version"))
        if not usable(item) or item.get("job_id") != job_id or current != (resume_id, revision, material_version):
            continue
        key = " ".join(item["question"].lower().split())
        if key not in found or item["verified_at"] > found[key][0]:
            found[key] = (item["verified_at"], item["question"], item["answer"])
    return tuple((question, answer) for _, question, answer in found.values())


def for_job(data_dir: Path, settings: OpenAnswers, applicant, job_id: str, resume) -> tuple | None:
    """What a runner gets for this job's open questions: None outside Qianqian mode (the user's own rule), else
    the verified answers for the materials it applies with now (possibly none: it stops at a required one)."""
    if not isinstance(applicant, materials.MaterialApplicant):
        return None
    return job_answers(
        Path(data_dir) / settings.neon.dir,
        job_id,
        resume_id=resume.id,
        revision=applicant.source.head,
        material_version=applicant.version(resume),
    )
