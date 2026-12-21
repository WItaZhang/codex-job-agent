"""One application attempt, its evidence and the result codes adapted from ApplyPilot."""

import re
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlparse

RESULT_CODES = ("APPLIED", "EXPIRED", "CAPTCHA", "LOGIN_ISSUE")


@dataclass(frozen=True)
class ApplySpec:
    """One application: the job, how far to go (stop before submit, or submit) and the files to upload."""

    job_id: str
    mode: str  # "stop" | "submit"
    url: str
    title: str
    company: str
    resume_pdf: Path
    resume_text: Path
    letter_txt: Path
    letter_pdf: Path
    onsite_ok: tuple[str, ...] = ()  # where on-site or hybrid jobs are fine (applicant.yaml); () keeps ApplyPilot's
    relocation: str | None = None  # the answer to relocation questions (applicant.yaml); None keeps ApplyPilot's
    sheet: str = ""  # added after the prompt: the answer sheet and checklist of an auto-submitted job
    resume: bool = False  # resuming a job held at a gate, after the user handled it
    resume_url: str | None = None  # the held tab's address now, when it is still open and the only one showing it
    resume_tab: str | None = None  # that tab's CDP id, to find it again after the run
    resume_generation: str | None = None
    resume_body: str | None = field(default=None, repr=False)  # in-memory extraction of an approved source PDF
    no_letter: bool = False  # no cover letter for this job: never write one, stop if one is required
    # Qianqian mode: the job's verified Neon answers as (question, answer); None keeps the user's own rule
    open_answers: tuple[tuple[str, str], ...] | None = field(default=None, repr=False)


@dataclass(frozen=True)
class ApplyOutcome:
    status: str  # applied, waiting, held, pending or failed
    reason: str | None
    notes: list[str] = field(default_factory=list)
    other_sites: list[str] = field(default_factory=list)
    emails: list[dict] = field(default_factory=list)
    log: str | None = None
    tab: dict | None = None  # a held job's tab: its CDP id and address
    last_url: str | None = None  # the last address the agent opened, to tell its tab apart
    chrome: list[str] = field(default_factory=list)  # what changed in the Chrome the agent did not do


def parse_result(output: str) -> str:
    """ApplyPilot's reading of the agent's final text: applied / expired / captcha / login_issue / failed:<why>."""
    for code in RESULT_CODES:
        if f"RESULT:{code}" in output:
            return code.lower()
    if "RESULT:FAILED" in output:
        for line in output.split("\n"):
            if "RESULT:FAILED" in line:
                tail = line[line.index("FAILED") + 6 :]
                reason = line.split("RESULT:FAILED:")[-1].strip() if ":" in tail else "unknown"
                reason = re.sub(r'[*`"]+$', "", reason).strip()
                return reason if reason in {"captcha", "expired", "login_issue"} else f"failed:{reason}"
        return "failed:unknown"
    return "failed:no_result_line"


SYSTEM_RESULTS = ("failed:no_result_line", "failed:timeout", "failed:stalled")
# Gates the user passes personally: the job waits as held, its tab kept.
GATES = ("captcha", "login_issue", "sso_required", "email_verification")


def outcome_status(mode: str, result: str, acted: bool = True) -> tuple[str, str | None]:
    """ApplyPilot's result for this run -> the apply-list status. A dry run that reports APPLIED filled the form;
    a site saying the user already applied means the job is done, in either mode. A run that made no tool call
    and gave no result never reached the site: the job goes back to pending. A gate holds
    the job for the user, in either mode."""
    if result == "applied":
        return ("waiting" if mode == "stop" else "applied"), None
    if result == "failed:already_applied":
        return "applied", "already_applied"
    if not acted and result in SYSTEM_RESULTS:
        return "pending", "system_error"
    reason = result.removeprefix("failed:")
    return ("held" if reason in GATES else "failed"), reason


def notes(output: str) -> list[str]:
    """The agent's NOTE lines, each once: the stream repeats the last message as the run's result."""
    said = [line.strip()[5:].strip() for line in output.splitlines() if line.strip().startswith("NOTE:")]
    return list(dict.fromkeys(said))


def last_url(events: list[dict]) -> str | None:
    """The last address the agent opened (browser_navigate, or browser_tabs with a url): a held job's tab is told
    apart by it when the site opened more than one."""
    urls = [
        str((event.get("input") or {}).get("url"))
        for event in events
        if event.get("name", "").endswith(("browser_navigate", "browser_tabs"))
        and (event.get("input") or {}).get("url")
    ]
    return urls[-1] if urls else None


def audit(events: list[dict], job_url: str) -> dict:
    """Sites opened other than the job's own, and emails sent, from the run's tool calls."""
    home = urlparse(job_url).hostname
    sites, emails = set(), []
    for event in events:
        name, data = event.get("name", ""), event.get("input") or {}
        if name.endswith("browser_navigate") or (name.endswith("browser_tabs") and data.get("url")):
            host = urlparse(str(data.get("url", ""))).hostname
            if host and host != home:
                sites.add(host)
        elif name.endswith("send_email"):
            to = data.get("to", "")
            emails.append(
                {"to": ", ".join(to) if isinstance(to, list) else str(to), "subject": data.get("subject", "")}
            )
    return {"other_sites": sorted(sites), "emails": emails}


def interrupted(mode: str, output: str, why: str) -> ApplyOutcome:
    """A launched submission can return to the pending list only after human review."""
    result = parse_result(output)
    if result == "failed:already_applied" or (mode == "submit" and result == "applied"):
        status, reason = outcome_status(mode, result)
    elif mode == "submit":
        status, reason = "held", "interrupted"
    else:
        status, reason = "failed", why
    issue = "浏览器身份失效" if why == "browser_identity_lost" else "申请执行或报告中断"
    return ApplyOutcome(status, reason, [f"{issue}。已停止本次运行，提交结果未知时不得自动重投。"])


def classify(
    mode: str, output: str, why: str | None, *, acted: bool, exit_code: int | None, stall_seconds: float, mail_note: str
) -> ApplyOutcome:
    """Interpret the worker's result independently of the browser activity report."""
    if why in ("browser_identity_lost", "runner_interrupted"):
        return interrupted(mode, output, why)
    if why == "stopped":
        return ApplyOutcome("pending", "stopped", ["你停下了这一步：这个岗位没有做完，网站上没有提交任何东西"])
    result = f"failed:{why}" if why else parse_result(output)
    status, reason = outcome_status(mode, result, acted=acted)
    said = notes(output)
    if status == "pending":
        last = [line.strip() for line in output.splitlines() if line.strip()]
        said = [last[-1][:300]] if last else [f"exit code {exit_code}"]
    if why == "stalled":
        said.append(f"投递 agent {stall_seconds:g} 秒没有任何输出，算卡住，已结束它")
    if mail_note:
        said.append(mail_note)
    return ApplyOutcome(status, reason, said)
