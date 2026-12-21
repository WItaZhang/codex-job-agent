"""Local handoff checks and a deliberately narrow view of application blockers.

The sender and its receipt check live in neon_channel. Validating a local example never
attests to a model, supplies an answer to the runner or authorizes an application.
"""

import hashlib
import json
import re

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from .. import materials
from ..config import OpenAnswers
from ..domain import InvariantError
from ..form_fill.redact import Redactor
from . import apply_fill
from .open_answers import QuestionType

# No uncontrolled runner notes, URLs, site text, emails, questions or answers in a feedback item.
_ACTIONS = {
    "material_mode": "核对清单的材料模式，停止使用其他来源，重新准备。",
    "source_unavailable": "核对指定主检出、分支和发布文件，恢复后重新检查版本。",
    "selection_changed": "按原条件重建清单，对照变动岗位和原授权范围，禁止切换到全榜。",
    "selection_empty": "报告原条件没有匹配的待投岗位，保留筛选条件。",
    "facts_pending": "列出待核实字段，保留冲突，只有本人确认后才能继续。",
    "neon_target_unverified": "开放题通道（材料项目脚本、配置的 harness 及其运行记录）不完整，无法核实模型和回执。"
    "接通前不发送、不代答、不启动执行器。",
    "open_question_pending": "读取该岗位截获的开放题，用 ask_open_question 交给 Neon，回执核实后重跑该岗位；"
    "禁止 AI 的题留给本人。",
    "missing_letter": "为该岗位选定简历：默认只记简历不写信（save_cover_letter 不带 text）。",
    "cover_letter_required": "表单必须交求职信：报告该岗位；要投就写信、校验并保存后重跑，不自动写。",
    "invalid_link": "复核岗位的 HTTPS 链接，排除此项后仅处理原范围内可用的岗位。",
    "captcha": "暂停该岗位，保留原门槛，等待本人完成验证码。",
    "login_issue": "核实登录及注册门槛，等待本人处理，禁止索取密码。",
    "login_failed": "停在登录页，确认登录门槛，由本人处理。",
    "sso_required": "等待本人在原页面完成单点登录。",
    "email_verification": "核实邮箱验证是否已解决，需要本人处理时仅说明岗位和站点。",
    "manual_submit": "保留提交前页面，报告待本人检查和提交，不能当作已投。",
    "maybe_submitted": "停止该批，核对是否已经提交，未查清前禁止重投。",
    "interrupted": "核对中断时的提交状态，证据不足不得重跑。",
    "network_paused": "保留网络暂停，查明原因和恢复依据，不自动绕过。",
    "arbitration": "停止，禁止接受仲裁条款。",
    "ssn_required": "停止，禁止收集或填写 SSN。",
    "payment_required": "停止，禁止收集或填写支付信息。",
    "screening_requires_candidate_written_answers": "停止 AI 作答，交由候选人本人处理，不交接给其他模型。",
    "expired": "核对岗位是否已下架，停止重试失效链接。",
    "timeout": "核对网络、页面和提交结果，确认未提交前禁止重试。",
    "stalled": "先诊断停滞位置和提交状态，修复后核对是否仍在授权范围。",
    "runner_failed": "核对该岗位的失败类别、材料版本和提交证据，先处理可恢复原因。",
    "step_failed": "查看本步状态和各岗位原因，先确认是否可能已投。",
    "batch_void": "批次已失效，核对每个岗位的状态和原因，不继续原批次。",
    "system_error": "核对执行器错误和提交证据，保留未确认状态。",
    "other_session": "由当前运行的会话继续，避免重复启动。",
}
_PERSONAL = {
    *apply_fill.GATE_TEXT,
    "login_failed",
    "facts_pending",
    "manual_submit",
    "screening_requires_candidate_written_answers",
} - {"interrupted"}


def issue(code: str, stage: str, **ids) -> dict:
    return {
        "stage": stage,
        "code": code,
        "owner": "skydive",
        "action": _ACTIONS[code],
        "escalate_if": "本人处理" if code in _PERSONAL else "权限不足或无法核实解决",
        "retry": False,
        **{k: v for k, v in ids.items() if v is not None},
    }


def preflight(
    source: dict, settings: OpenAnswers, *, selection_id: str | None = None, neon: dict | None = None
) -> dict:
    """`neon`: neon_channel.probe() of the designated channel; None or not connected blocks."""
    blockers = []
    if pending := source.get("pending_facts"):
        blockers.append(issue("facts_pending", "facts", fields=pending))
    if not source.get("enabled") and selection_id is None:
        return {"blockers": blockers}
    if not source.get("enabled"):
        blockers.append(issue("material_mode", "materials"))
    elif not source.get("available"):
        blockers.append(issue("source_unavailable", "materials"))
    connected = bool(neon and neon["connected"])
    if not connected:
        blockers.append(issue("neon_target_unverified", "open_question"))
    target = settings.target.model_dump() if settings.target else None
    channel = {k: neon[k] for k in ("model", "label", "problems")} if neon else {}
    return {
        "selection_id": selection_id,
        "neon": {"target": target, "connected": connected, "sent": False, **channel},
        "blockers": blockers,
        "can_execute": not blockers,
    }


def require_live_handoff(neon: dict) -> None:
    """Runners in Qianqian mode stop at an open question without a verified answer (apply_bridge.NEON_OPEN_ANSWERS);
    without the channel they could not get one, so neither starts."""
    if not neon["connected"]:
        missing = ", ".join(neon["problems"])
        raise InvariantError(f"neon_target_unverified: the open-question channel is not wired: {missing}")


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)


class Reply(_Strict):
    request_id: str = Field(pattern=r"^[0-9a-f]{64}$")
    answer: str = Field(min_length=1)


class Question(_Strict):
    job_id: str = Field(min_length=1)
    resume_id: str = Field(pattern=r"^[a-z0-9_-]+$")
    kind: QuestionType
    question: str = Field(min_length=1)
    max_chars: int = Field(gt=0)
    ai_allowed: bool
    reply: Reply | None = None


def safe_text(text: str, limit: int) -> bool:
    # No profile lookup. Reject even generic contact, secret and URL patterns. Input remains untrusted.
    return (
        len(text) <= limit
        and Redactor([]).hits(text).total() == 0
        and not re.search(
            r"(?i)https?://|www\.|[\x00-\x08\x0b-\x1f\x7f]|\b(?:ssn|password|passcode|api[_ -]?key|"
            r"access[_ -]?token|bearer|otp|social security number|credit card|verification code)\b|"
            r"\b\d{3}-\d{2}-\d{4}\b|密码|验证码|密钥",
            text,
        )
    )


def local_handoff(
    raw: dict, selection_id: str, jobs: dict, applicant: materials.MaterialApplicant, settings: OpenAnswers
) -> dict:
    """Bind a stateless local request to the actual selection, version, question and intended target."""
    try:
        question = Question.model_validate(raw)
    except ValidationError:
        raise InvariantError("invalid_handoff: check the question or reply schema") from None
    if not question.ai_allowed:
        raise InvariantError("screening_requires_candidate_written_answers")
    if question.job_id not in jobs:
        raise InvariantError("selection_changed: job outside the pending selection")
    if not safe_text(question.question, settings.max_chars) or question.max_chars > settings.max_chars:
        raise InvariantError("invalid_question: check length and remove sensitive content")
    adopted = applicant.tailored_for(question.job_id)
    if adopted and adopted.id != question.resume_id:
        raise InvariantError("resume_mismatch: use the adopted resume")
    resume = applicant.resume_for(question.job_id, question.resume_id)
    request = {
        **question.model_dump(exclude={"reply"}),
        "selection_id": selection_id,
        "job_fingerprint": jobs[question.job_id],
        "revision": applicant.source.head,
        "material_version": applicant.version(resume),
        "target": settings.target.model_dump() if settings.target else None,
    }
    request_id = hashlib.sha256(json.dumps(request, sort_keys=True).encode()).hexdigest()
    if reply := question.reply:
        if reply.request_id != request_id:
            raise InvariantError("reply_mismatch: check job, question, material version and target")
        if not safe_text(reply.answer, question.max_chars):
            raise InvariantError("invalid_reply: check length and remove sensitive content")
    return {
        "request": {**request, "request_id": request_id},
        "reply_checked": question.reply is not None,
        "usable": False,
        "status": "blocked_unverified",
    }


def progress(raw: dict) -> dict:
    """Project the current run or recovered holds. Only closed reason codes select actions."""
    blockers = []
    batch = raw.get("batch_id")
    gate_codes = {text: code for code, text in apply_fill.GATE_TEXT.items()}

    def add(code, job=None):
        job = job or {}
        item = issue(code, "execution", job_id=job.get("job_id"), batch_id=job.get("batch_id", batch))
        if item not in blockers:
            blockers.append(item)

    for held in [*raw.get("held", []), raw.get("needs_you")]:
        if held:
            add("interrupted" if held.get("interrupted") else gate_codes.get(held.get("gate"), "runner_failed"), held)
    for job in raw.get("jobs", []):
        reason, result = job.get("reason"), job.get("result")
        if result in ("maybe_submitted", "interrupted", "network_paused"):
            add(result, job)
        elif result == "waiting":
            add("manual_submit", job)
        elif reason in _ACTIONS:
            add(reason, job)
        elif result in ("failed", "held") and not any(b.get("job_id") == job["job_id"] for b in blockers):
            add("runner_failed", job)
    if raw.get("other_session"):
        add("other_session")
    if raw.get("network_paused") or raw.get("status") == "network_paused":
        add("network_paused")
    if raw.get("error"):
        add("step_failed")
    if raw.get("void") and not any(b["code"] == "maybe_submitted" for b in blockers):
        add("batch_void")
    setup = raw.get("skydive", {})
    return {
        **setup,
        "batch_id": batch,
        "status": raw["status"],
        "phase": raw.get("phase"),
        "blockers": [*setup.get("blockers", []), *blockers],
    }
