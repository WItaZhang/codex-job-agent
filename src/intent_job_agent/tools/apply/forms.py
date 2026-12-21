"""Read fill-only inputs, run a form and translate its report into an application result."""

import dataclasses
import json
from pathlib import Path

from ... import apply_bridge
from ...applications import apply_fill
from ...browser import monitor
from ...domain import InvariantError
from ...form_fill import cli as form_fill_report
from ...form_fill import runner as form_fill
from ...form_fill.models import JobList, JobReport
from ...form_fill.redact import Redactor
from ...form_fill.report import CONCLUSIONS as FORM_FILL_CONCLUSIONS
from ...form_fill.report import REASONS as FORM_FILL_REASONS
from ...store import Store
from ..context import ToolContext
from . import applicants, session


@dataclasses.dataclass(frozen=True)
class _FormFilled:
    """A job of an apply step filled by the form-fill module, read by apply_status like an ApplyOutcome."""

    status: str
    reason: str
    notes: tuple[str, ...]
    other_sites: tuple[str, ...]
    conclusion: str  # the report's conclusion in Chinese, with why it was not filled
    todo: tuple[str, ...]
    report: str | None  # the job's report (<run>/<job>.json)
    recording_id: str | None
    emails: tuple = ()  # the form-fill module never sends email
    tab: dict | None = None  # the job's tab, kept for a held job
    chrome: tuple[str, ...] = ()  # what changed in the applying Chrome that the agent did not do
    run_id: str | None = None


HELD_TODO = "等你处理（{gate}）：请在投递用的 Chrome 里那个标签页里处理完，再恢复，系统会接着做。"


def fill_context(box: ToolContext, applicant, inputs, *, browser=None) -> form_fill.RunContext:
    run_id = form_fill.new_run_id()
    return form_fill.RunContext(
        run_id=run_id,
        run_dir=box.data_dir / box.settings.form_fill.dir / "runs" / run_id,
        settings=session.browser_settings(box),
        applicant=applicant,
        answers=inputs.answers,
        checklist=inputs.checklist,
        redactor=inputs.redactor,
        runner=browser if browser is not None else session.open_browser(box, applicant),
        open_answers=inputs.open_answers,
        pairs_dir=session.pairs_dir(box),
    )


@dataclasses.dataclass(frozen=True)
class TabCheck:
    origins: list[str]
    checked: bool

    def notice(self) -> dict:
        result = {"personal_tabs": self.origins}
        if self.origins:
            result["warning"] = form_fill.PERSONAL_TABS_WARNING.format(tabs="、".join(self.origins))
        elif not self.checked:
            result["warning"] = form_fill.PERSONAL_TABS_UNCHECKED
        return result


def inspect_tabs(ctx: form_fill.RunContext, jobs: JobList) -> TabCheck:
    """Only probe an existing browser. The same masked origins appear in the receipt and the report."""
    try:
        tabs = ctx.runner.open_tabs()
    except Exception:
        tabs = None
    origins = form_fill.personal_tabs(tabs or [], ctx.settings.apply.blocked_origins, [job.url for job in jobs.jobs])
    return TabCheck([ctx.redactor.mask(origin) for origin in origins], tabs is not None)


def checked_inputs(box: ToolContext, applicant, list_path: Path):
    """The list, answers.yaml, checklist.yaml and profile.json, checked; nothing starts if anything is wrong."""
    inputs = form_fill.load_inputs(list_path, applicant, box.settings)
    conflicts = applicants.profile_conflicts(box, applicant, inputs.answers)
    if conflicts:
        raise InvariantError(
            "profile.json and answers.yaml disagree on: " + "; ".join(conflicts) + ". Make them agree first."
        )
    return inputs


def make_hold(item: dict, phase: str, batch_id: str, outcome, times: int = 1) -> dict:
    """What the database keeps of a job held at a gate: its notes are already masked."""
    tab = outcome.tab or {}
    return {
        "batch_id": batch_id,
        "phase": phase,
        "n": item["n"],
        "mode": item["mode"],
        "via": item["via"],
        "reason": outcome.reason,
        "note": "；".join(n for n in outcome.notes if n) or None,
        "tab_id": tab.get("id"),
        "generation": tab.get("generation"),
        "tab_url": tab.get("url"),
        "times": times,
        "closed_by_runner": False,
    }


def unattended_close(job_id: str, outcome, writer: Store, browser) -> None:
    """An unattended run's job at a gate, already recorded: its own tab is closed by
    its CDP id and the list keeps its address only, so it is reopened from there. A tab that cannot be closed
    changes nothing else."""
    if outcome is None or outcome.reason not in apply_fill.GATES or outcome.status not in ("held", "failed"):
        return
    tab = getattr(outcome, "tab", None) or {}
    if tab.get("id"):
        try:
            if browser.close_tab(tab) is not True:
                return
        except Exception:  # noqa: BLE001 - keep the original binding when closing is unconfirmed
            return
        if outcome.status == "held":
            writer.update_hold(job_id, tab_id=None, generation=None, closed_by_runner=True)


def masked(outcome: apply_bridge.ApplyOutcome, redactor: Redactor) -> apply_bridge.ApplyOutcome:
    """ApplyPilot's result as the apply list and the attempt log keep it: a short result code, and any free text
    the agent wrote after RESULT:FAILED: masked into the notes, like the notes themselves. A held
    tab's address is masked too: a page address may carry the e-mail."""
    code = apply_fill.short_code(outcome.reason)
    said = [outcome.reason] if code != outcome.reason else []
    notes = [redactor.mask(text) for text in [*said, *outcome.notes]]
    tab = {**outcome.tab, "url": redactor.mask(outcome.tab.get("url") or "")} if outcome.tab else None
    chrome = [redactor.mask(line) for line in outcome.chrome]
    return dataclasses.replace(outcome, reason=code, notes=notes, tab=tab, chrome=chrome)  # a held tab's kept


def closed(check, store: Store, job_id: str) -> apply_bridge.ApplyOutcome | None:
    """The result of a job found closed before its browser opens: the same as the
    agent reporting RESULT:EXPIRED. None when it is open or cannot be told, including when the check fails."""
    try:
        verdict = check(store.job(job_id), store)
    except Exception:  # noqa: BLE001 - fail open: the job runs as before
        return None
    if verdict.state != "closed":
        return None
    why = f"开投前检查：{apply_fill.LABELS['expired']}（{verdict.evidence}），没有打开浏览器"
    return apply_bridge.ApplyOutcome("failed", "expired", [why])


def outcome_note(outcome: apply_bridge.ApplyOutcome) -> str | None:
    """An auto-submitted job's note in the apply list: its result code, the agent's notes, and what changed in
    the applying Chrome that it did not do."""
    used = [f"{monitor.CHROME_USE}：{line}" for line in outcome.chrome]
    return "; ".join(x for x in [outcome.reason, *outcome.notes, *used] if x) or None


def fill_one(box: ToolContext, entry, ctx, *, resume=None) -> "_FormFilled":
    """One job through the form-fill module, then its report, as the apply list's status. The run's reports and
    summary.md are written again after every job."""
    outcome = form_fill.run_job(entry, ctx, **({"resume": resume} if resume else {}))
    sites = tuple(outcome.other_sites)
    try:
        form_fill_report.run_report(ctx.run_id, box.data_dir, box.settings)
        path = ctx.run_dir / f"{entry.id}.json"
        report = JobReport.model_validate_json(path.read_text(encoding="utf-8"))
    except Exception as error:  # noqa: BLE001 - no report: say so, and judge from the run's own outcome
        why = ctx.redactor.mask(f"报告没出来：{type(error).__name__}: {error}")[:300]
        if outcome.checks.get("not_submitted") is False:  # a page said "received"
            conclusion = "maybe_submitted"
        elif outcome.agent_result in (None, "dry_run"):  # filled up to submit, as far as the agent said
            conclusion = "unreadable"
        else:
            conclusion = "not_filled"
        report = JobReport(
            job_id=entry.id,
            status=outcome.status,
            agent_result=outcome.agent_result,
            conclusion=conclusion,
            notes=(*outcome.notes, why),
        )
        path = None
    result = apply_fill.application_result(report)
    code = apply_fill.short_code(result.reason)  # the agent's free text (already masked) moves to the notes
    said = (result.reason,) if code != result.reason else ()
    conclusion = FORM_FILL_CONCLUSIONS[report.conclusion]
    if report.not_filled_reason:
        reason = FORM_FILL_REASONS.get(report.not_filled_reason, report.not_filled_reason)
        conclusion = f"{conclusion}：{reason}"
    todo = tuple(report.todo)
    if result.status == "held":  # the report says "重跑" for the module run alone; /apply resumes it instead
        gate = HELD_TODO.format(gate=apply_fill.GATE_TEXT.get(code, code))
        todo = (gate, *(item for item in todo[1:] if "重跑" not in item))
    return _FormFilled(
        status=result.status,
        reason=code,
        notes=(*said, *report.notes),
        other_sites=sites,
        conclusion=conclusion,
        todo=todo,
        report=str(path) if path else None,
        recording_id=outcome.recording_id or report.recording_id,  # the report's copy went through the mask
        tab={"id": outcome.tab_id, "url": outcome.tab_url, "generation": outcome.generation}
        if outcome.tab_id
        else None,
        chrome=tuple(outcome.chrome),
        run_id=ctx.run_id,
    )


def continue_fill(box: ToolContext, entry, ctx, source):
    """One immutable attempt, even when a live batch encounters another gate on the same application."""
    run_id = form_fill.new_run_id()
    attempt = dataclasses.replace(ctx, run_id=run_id, run_dir=ctx.run_dir.parent / run_id)
    jobs = JobList(jobs=[entry])
    list_path = ctx.run_dir / f"{run_id}.json"
    list_path.write_text(jobs.model_dump_json(indent=2), encoding="utf-8")
    form_fill.begin_feasibility(attempt, list_path, jobs)
    outcome = fill_one(box, entry, attempt, resume=source)
    form_fill.finish_feasibility(attempt)
    path = ctx.run_dir / form_fill_report.CONTINUATIONS_FILE
    links = json.loads(path.read_text()) if path.exists() else []
    links.append({"job_id": entry.id, "run_id": run_id})
    staged = path.with_suffix(".tmp")
    staged.write_text(json.dumps(links), encoding="utf-8")
    staged.replace(path)
    return outcome
