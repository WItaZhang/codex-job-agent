"""Revalidate a prepared batch and execute one step, persisting each result as it arrives."""

import dataclasses

from ... import apply_bridge
from ...applications import apply_fill, liveness
from ...domain import InvariantError
from ...form_fill import runner as form_fill
from ...form_fill.models import JobList
from ...store import Store
from .. import shortlist
from ..context import ToolContext
from . import applicants, execution, forms, phases, runner_inputs, runs, session
from .runs import REMINDER


def start_applying(box: ToolContext, batch_id: str, summary: str, unattended: bool = False) -> dict:
    """Start one validated step within this user's explicit scope. This can submit applications.
    Do not start a submit step without authority covering those jobs. Use unattended=true only when
    the user said they are away and work should continue. A job at a gate stays on the held list.
    Its tab stays open by default. Unattended mode tries to close that job's own tab.
    Explicit review jobs stop before submit; default batches have no review step. `summary` must match the step
    exactly as returned by preparation. The reviewed jobs and the careful companies are filled by the form-fill
    module (stop before submit, one report each); the rest are submitted by ApplyPilot with the answer sheet
    and the checklist. Nothing starts when the step's form-fill list, answers.yaml, checklist.yaml or
    profile.json do not pass their checks, or when profile.json and answers.yaml disagree. When mail, bank,
    payment, password-manager or school tabs are open in the applying Chrome, `warning` names them: show it."""
    data, phase = _current_step(box, batch_id, summary)
    jobs = phases.phase_jobs(data, phase)
    same = _validate_jobs(box, data, jobs)
    applicant = box.files.ready_applicant()
    jobs = _apply_protection(box, applicant, jobs, same)
    actual = {job["job_id"]: job for job in jobs}
    data["jobs"] = [actual.get(job["job_id"], job) for job in data["jobs"]]

    list_path = runner_inputs.step_list(box, batch_id, phase, jobs)
    inputs = forms.checked_inputs(box, applicant, list_path)
    filled = [job["job_id"] for job in jobs if job["mode"] in apply_fill.FORM_FILL_MODES]
    specs = _runner_specs(box, jobs, inputs, filled)
    entries = {entry.id: entry for entry in inputs.jobs.jobs}
    ctx, tabs = _begin_forms(box, applicant, inputs, list_path, entries, filled)
    runner = session.application_runner(box, applicant)
    check = box.liveness_check or liveness.Checker(
        box.settings.apply.liveness, execution_mode=box.settings.execution_mode
    )
    closer = (ctx.runner if ctx else session.open_browser(box, applicant)) if unattended else None
    data["phases"][phase] = "running"
    data.pop("interrupted", None)
    run = execution.begin(
        box,
        [{**job, "via": "form_fill" if job["job_id"] in filled else "applypilot"} for job in jobs],
        ctx,
        decision={"batch_id": batch_id, "phase": phase, "form_fill": filled, "unattended": unattended},
        batch=(batch_id, phase, data.pop("day"), data),
    )

    def process(writer: Store) -> None:
        for item in execution.pending(box, run, writer):
            job_id = item["job_id"]
            attempt = {"batch_id": batch_id, "phase": phase, "mode": item["mode"], "via": item["via"]}
            if (gone := forms.closed(check, writer, job_id)) is not None:
                outcome, note = gone, forms.outcome_note(gone)
            elif item["via"] == "form_fill":
                outcome = forms.fill_one(box, entries[job_id], ctx)
                note = apply_fill.note(outcome.reason, outcome.conclusion, ctx.run_id, outcome.notes)
                attempt["run_id"] = ctx.run_id
            else:
                outcome = _submit(box, item, runner, specs[job_id], inputs.redactor)
                note = forms.outcome_note(outcome)
            execution.finish_job(run, item, outcome)
            if runs.stopped(outcome):
                item["state"] = "stopped"
                continue
            # Persist each result before the next site. A crash must not leave a completed application pending.
            hold = forms.make_hold(item, phase, batch_id, outcome) if outcome.status == "held" else None
            writer.record_application_result(
                job_id, outcome.status, note, attempt={**attempt, "reason": outcome.reason}, hold=hold
            )
            if closer is not None:
                forms.unattended_close(job_id, outcome, writer, closer)
            item["state"] = "done"

    execution.execute(box, run, ctx, inputs.redactor, process)
    result = {
        "batch_id": batch_id,
        "phase": phase,
        "status": run["status"],
        "jobs": len(jobs),
        "reminder": REMINDER,
    }
    if ctx is not None:
        result.update(form_fill_run=ctx.run_id, **tabs.notice())
    return result


def _current_step(box: ToolContext, batch_id: str, summary: str) -> tuple[dict, str]:
    runs.require_idle(box)
    runner_inputs.check_batch_source(box, box.store.apply_batch(batch_id))
    runs.sync_apply_results(box)
    runs.refuse_other_session(box)
    data = phases.settle(box, batch_id)
    if data.get("review_holds"):
        raise InvariantError(f"第一步还在等 {phases.waiting_on(box, data)} 处理完；实际门槛处理完再继续")
    phase = phases.next_phase(data)
    if phase is None:
        raise InvariantError(f"Batch {batch_id} has no step left to start")
    if summary != phases.phase_summary(box, batch_id, data, phase):
        raise InvariantError("The summary does not match the step shown to the user")
    return data, phase


def _validate_jobs(box: ToolContext, data: dict, jobs: list[dict]) -> dict[str, list[str]]:
    """Recheck the selection and reuse one duplicate grouping across the entire step."""
    if sid := data.get("selection_id"):
        current = {row["job_id"] for row in shortlist.selected_rows(box, box.store.apply_selection(sid))}
        if any(job["job_id"] not in current for job in jobs):
            raise InvariantError("selection_changed: prepare a new scoped batch")
    applications = box.store.applications()
    moved = [job["job_id"] for job in jobs if applications.get(job["job_id"], {}).get("status") != "pending"]
    if moved:
        raise InvariantError(f"Jobs {moved} are no longer pending; prepare a new batch")
    same = shortlist.same_posting(box, applications)
    step = [job["job_id"] for job in jobs]
    taken = [
        job_id
        for job_id in step
        if any(
            other != job_id and (other in step or applications.get(other, {}).get("status", "pending") != "pending")
            for other in same.get(job_id, [])
        )
    ]
    if taken:  # a batch prepared before postings were merged
        raise InvariantError(
            f"Jobs {taken} share a posting with another job of this step or one already tried; prepare a new batch"
        )
    no_letter = [job["job_id"] for job in jobs if not box.files.has_choice(job["job_id"])]
    if no_letter:
        raise InvariantError(f"Jobs {no_letter} have no cover letter yet")
    return same


def _apply_protection(box: ToolContext, applicant, jobs: list[dict], same: dict[str, list[str]]) -> list[dict]:
    """Only downgrade to fill-only. Include the names known at preparation and every current listing."""
    routed = []
    for job in jobs:
        job_id = job["job_id"]
        names = applicants.company_names(box, job_id, same.get(job_id, []))
        companies = list(dict.fromkeys((*job.get("companies", []), *names)))
        item = {**job, "companies": companies}
        if job["mode"] == "submit" and (
            job.get("protected") or applicants.protected_company(box, job_id, applicant, companies)
        ):
            item.update(mode="careful", protected=True)
        routed.append(item)
    return routed


def _runner_specs(box: ToolContext, jobs: list[dict], inputs: form_fill.Inputs, filled: list[str]) -> dict:
    sheet = form_fill.instructions(inputs.answers, inputs.checklist, inputs.open_answers)
    specs = {}
    for job in jobs:
        job_id = job["job_id"]
        if job_id in filled:
            specs[job_id] = runner_inputs.application_spec(box, job_id, "stop")
        else:
            spec = runner_inputs.application_spec(box, job_id, "submit", job["companies"])
            specs[job_id] = dataclasses.replace(spec, sheet=sheet)
    return specs


def _begin_forms(box: ToolContext, applicant, inputs, list_path, entries, filled):
    if not filled:
        return None, None
    ctx = forms.fill_context(box, applicant, inputs)
    jobs = JobList(jobs=[entries[j] for j in filled])
    tabs = forms.inspect_tabs(ctx, jobs)
    form_fill.begin_feasibility(ctx, list_path, jobs, tabs.origins, checked=tabs.checked)
    return ctx, tabs


def _submit(box: ToolContext, item, runner, spec, redactor):
    """Check the current protection list again immediately before invoking the submit-capable runner."""
    if applicants.submission_block(box, item["job_id"], item["companies"]):
        return apply_bridge.ApplyOutcome(
            "pending", "protection_changed", ["公司保护变化或名单不可读取；未启动此岗位，请重新准备。"]
        )
    return forms.masked(runner(spec), redactor)
