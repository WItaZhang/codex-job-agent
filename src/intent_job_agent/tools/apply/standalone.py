"""Independent form filling and original-page continuation. This path never submits."""

import json
from collections.abc import Callable
from pathlib import Path
from urllib.parse import urlparse

from ...browser import browser_session, watchdog
from ...domain import InvariantError
from ...form_fill import cli as form_fill_report
from ...form_fill import continuation as form_fill_continuation
from ...form_fill import recording as form_fill_recording
from ...form_fill import runner as form_fill
from ...form_fill.models import JobList, ListEntry
from ...network_dreaming import batch_status
from ...store import Store
from ..context import APPROVED_VIA, ToolContext, _running
from . import answers, forms, runs, session


def _continuation_receipt(box: ToolContext, row: dict) -> dict:
    if row["result"] is not None:
        return {**row["result"], "reused": True}
    activity = box.store.activity()
    return {
        "run_id": row["run_id"],
        "reused": True,
        "status": "running" if activity and activity.get("run_id") == row["run_id"] else "interrupted",
        "message": "Existing continuation retained; no duplicate worker was started",
    }


def get_form_fill_gate(box: ToolContext, run_id: str, job_id: str) -> dict:
    """Inspect a saved form-fill gate in its exact browser, without starting Chrome or an agent.
    This checks metadata, not whether the user has cleared the page. No code or private page contents returned."""
    if previous := box.store.form_fill_continuation(run_id, job_id):
        return {"can_resume": False, "continuation": _continuation_receipt(box, previous)}
    source = form_fill_continuation.load_source(box.data_dir, session.browser_settings(box), run_id, job_id)
    try:
        browser = session.open_browser(box, box.files.load_applicant())
        target = form_fill_continuation.select_target(source, browser.open_tabs())
    except form_fill_continuation.SelectionError as error:
        reason_code, reason = error.code, str(error)
    except browser_session.BrowserIdentityLost:
        reason_code = "browser_identity_unverified"
        reason = "Original browser identity could not be verified; nothing was opened"
    except Exception:
        reason_code = "inspection_failed"
        reason = "Original browser/tab inspection failed; nothing was opened"
    else:
        return {
            "can_resume": True,
            "run_id": run_id,
            "job_id": job_id,
            "gate": source.gate,
            "tab_id": target["id"],
            "generation": target["generation"],
            "site": urlparse(target["url"]).hostname,
            "inspection": "Exact browser/tab metadata; page state is rechecked before actions",
            "next": "resume_form_fill with the matching list; supply only a current email code if needed",
        }
    return {
        "can_resume": False,
        "run_id": run_id,
        "job_id": job_id,
        "reason_code": reason_code,
        "reason": reason,
    }


def resume_form_fill(
    box: ToolContext,
    list_path: str,
    run_id: str,
    job_id: str,
    verification_code: str | None = None,
    code_received_at: str | None = None,
) -> dict:
    """Continue one original form-fill tab, always stopping before Submit. Never opens a replacement tab.
    Repeated source run/job requests return the same durable continuation. A code is optional, only for that
    email gate, with an ISO received time including timezone. It is not persisted for retries. Use only within
    this user's authorized application scope. A host may retain tool arguments in its own transcript."""
    if previous := box.store.form_fill_continuation(run_id, job_id):
        return _continuation_receipt(box, previous)
    try:
        if _running(box._form_fill_run) or _running(box._apply_run):
            raise InvariantError("A browser task is still running")
        runs.refuse_other_session(box)
    except InvariantError:
        # Another caller may have reserved this exact continuation after our first lookup.
        if previous := box.store.form_fill_continuation(run_id, job_id):
            return _continuation_receipt(box, previous)
        raise
    applicant = box.files.ready_applicant()
    settings = session.browser_settings(box)
    source = form_fill_continuation.load_source(box.data_dir, settings, run_id, job_id)
    inputs = form_fill.load_inputs(list_path, applicant, box.settings)
    entries = [e for e in inputs.jobs.jobs if e.id == job_id]
    if len(entries) != 1 or (entries[0].url, entries[0].company, entries[0].title) != (
        source.url,
        source.company,
        source.title,
    ):
        raise InvariantError("The list does not match the original application")
    entry = entries[0]
    browser = session.open_browser(box, applicant)
    form_fill_continuation.select_target(source, browser.open_tabs())
    if verification_code is not None:
        verification_code = form_fill_continuation.validate_code(
            source,
            verification_code,
            code_received_at,
            max_age=box.settings.form_fill.verification_code_max_age_seconds,
        )
    ctx = forms.fill_context(box, applicant, inputs, browser=browser)
    jobs = JobList(jobs=(entry,))
    run = _new_run(ctx, list_path, [_job_row(entry, 1, "running")])
    run["source_run"] = run_id
    owner = session.process_owner(box)
    answers.end_watch(box)
    row, created = box.store.reserve_form_fill_continuation(run_id, job_id, ctx.run_id, owner)
    if not created:
        return _continuation_receipt(box, row)

    # Keep the verification code in the closure only, out of the run, receipt and trace.
    def continue_job(writer: Store) -> None:
        form_fill.begin_feasibility(ctx, list_path, jobs)
        outcome = form_fill.run_job(entry, ctx, resume=source, verification_code=verification_code)
        run["jobs"][0].update(state="done", outcome=outcome)

    _execute(box, owner, ctx, run, continue_job)
    return {"run_id": ctx.run_id, "source_run": run_id, "job_id": job_id, "status": run["status"], "reused": False}


def start_form_fill(box: ToolContext, list_path: str) -> dict:
    """Fill every job on a form-fill list up to the final submit button and stop there; never submits. Checks
    the list, answers.yaml and checklist.yaml first and starts nothing if any of them is invalid. Runs in the
    background in the applying Chrome, one job at a time, and not while an apply step runs. Each job's pages
    are recorded as the agent fills them (recordings/<recording id>/) and listed in the run's feasibility.md
    for the user to mark against the open tab; at the end every job gets its report and the run a summary.md.
    Existing incomplete visits are returned in blocked with their source run; inspect and resume the original
    tab. Completed ones are skipped. A deliberate new visit needs revisit, restart_from naming the latest run
    and restart_reason in the list. That instruction becomes stale after one visit. Poll form_fill_status.
    `list_path`: the list file (absolute,
    or relative to the project folder).
    When mail, bank, payment, password-manager or school tabs are open in that Chrome, the result lists their
    sites under `personal_tabs` with a `warning`: show it to the user. A `warning` also says when that Chrome was
    not running yet, so the tabs could not be checked. The run goes on regardless."""
    if _running(box._form_fill_run):
        raise InvariantError("A form-fill run is still running; check form_fill_status")
    if _running(box._apply_run):
        raise InvariantError("An apply step is using the applying Chrome; wait for it (apply_status)")
    runs.refuse_other_session(box)
    applicant = box.files.ready_applicant()
    inputs = form_fill.load_inputs(list_path, applicant, box.settings)
    ctx = forms.fill_context(box, applicant, inputs)
    jobs = inputs.jobs
    rows, blocked, skipped = _plan_jobs(ctx, jobs)
    if blocked and not any(row["state"] == "queued" for row in rows):
        return {"status": "blocked", "run_id": None, "jobs": 0, "blocked": blocked, "skipped": skipped}

    tabs = forms.inspect_tabs(ctx, jobs)
    report = form_fill.begin_feasibility(ctx, list_path, jobs, tabs.origins, checked=tabs.checked)
    (ctx.run_dir / form_fill_report.SKIPPED_FILE).write_text(json.dumps(skipped, ensure_ascii=False), "utf-8")
    run = _new_run(ctx, list_path, rows)
    run.update(
        feasibility=str(report),
        personal_tabs=tabs.origins,
        personal_tabs_checked=tabs.checked,
        skipped=skipped,
        blocked=blocked,
    )
    owner = session.process_owner(box)
    answers.end_watch(box)
    box.store.begin_activity(owner, "form_fill", run_id=ctx.run_id)
    _execute(box, owner, ctx, run, lambda writer: _visit_jobs(ctx, run, jobs, writer))
    return {
        "run_id": ctx.run_id,
        "status": run["status"],
        "jobs": len(rows),
        "feasibility": run["feasibility"],
        "skipped": skipped,
        "blocked": blocked,
        **tabs.notice(),
    }


def _job_row(entry: ListEntry, n: int, state: str) -> dict:
    return {
        "n": n,
        "job_id": entry.id,
        "company": entry.company,
        "title": entry.title,
        "state": state,
        "outcome": None,
        "recording_id": form_fill_recording.recording_id(entry.url),
    }


def _new_run(ctx: form_fill.RunContext, list_path: str, rows: list[dict]) -> dict:
    return {
        "run_id": ctx.run_id,
        "status": "running",
        "error": None,
        "list": str(Path(list_path).expanduser().resolve()),
        "feasibility": str(ctx.run_dir / form_fill.REPORT_FILE),
        "summary": None,
        "skipped": [],
        "blocked": [],
        "closed": False,
        "jobs": rows,
    }


def _plan_jobs(ctx: form_fill.RunContext, jobs: JobList) -> tuple[list[dict], list[dict], list[dict]]:
    rows, blocked, skipped = [], [], []
    root = form_fill.recordings_root(ctx)
    for n, entry in enumerate(jobs.jobs, start=1):
        row = _job_row(entry, n, "queued")
        rec_id = row["recording_id"]
        action, last = form_fill_recording.plan_visit(root / rec_id, entry)
        if action == "blocked":
            row["state"] = "blocked"
            blocked.append(_blocked_visit(entry, rec_id, last))
        elif action != "visit":
            row["state"] = "skipped"
            skipped.append(
                {
                    "job_id": entry.id,
                    "recording_id": rec_id,
                    "last_run": last.get("run"),
                    "last_conclusion": last.get("conclusion"),
                }
            )
        rows.append(row)
    return rows, blocked, skipped


def _visit_jobs(ctx: form_fill.RunContext, run: dict, jobs: JobList, writer: Store) -> None:
    for item, entry in zip(run["jobs"], jobs.jobs, strict=True):
        if item["state"] != "queued":
            continue
        # Recheck under exclusive browser ownership. Another visit may have completed since planning.
        rec_id = item["recording_id"]
        action, prior = form_fill_recording.plan_visit(form_fill.recordings_root(ctx) / rec_id, entry)
        if action != "visit":
            item["state"] = "blocked"
            run["blocked"].append(_blocked_visit(entry, rec_id, prior))
            continue
        if prior:
            writer.record_decision(
                None,
                "form_fill_restart",
                {
                    "job_id": entry.id,
                    "source_run": prior["run"],
                    "run_id": ctx.run_id,
                    "reason": ctx.redactor.mask(entry.restart_reason),
                    "approved_via": APPROVED_VIA,
                },
            )
        item["state"] = "running"
        outcome = form_fill.run_job(entry, ctx)
        item.update(state="done", outcome=outcome)
        if outcome.agent_result in ("browser_identity_lost_before_launch", "browser_identity_lost"):
            run.update(error=outcome.agent_result, status="failed")
            break
    (ctx.run_dir / form_fill_report.BLOCKED_FILE).write_text(
        json.dumps(run["blocked"], ensure_ascii=False), encoding="utf-8"
    )


def _close(box: ToolContext, owner: tuple[int, str], run: dict, store: Store, *, started: bool) -> None:
    """A lost receipt must never strand the browser or release a different run's reservation."""
    try:
        if source := run.get("source_run"):
            result = box.form_fill_status() if started else {"run_id": run["run_id"], "status": "failed"}
            store.finish_form_fill_continuation(source, run["jobs"][0]["job_id"], result)
    finally:
        try:
            store.end_activity(owner, run_id=run["run_id"], outcome=batch_status(run))
        finally:
            run["closed"] = True


def _execute(
    box: ToolContext, owner: tuple[int, str], ctx: form_fill.RunContext, run: dict, process: Callable[[Store], None]
) -> None:
    box._form_fill_run = run

    def work():
        writer = None
        try:
            writer = Store(box.store.path, box.settings)
            runs.record_agents(box, writer)
            process(writer)
            form_fill.finish_feasibility(ctx)
            run["summary"] = str(form_fill_report.run_report(ctx.run_id, box.data_dir, box.settings))
            if run["status"] == "running":
                run["status"] = "done"
        except Exception as error:
            # A continuation exception might contain the supplied verification code.
            message = (
                "Continuation failed. Inspect its redacted report before retrying"
                if run.get("source_run")
                else ctx.redactor.mask(f"{type(error).__name__}: {error}")[:300]
            )
            run.update(status="failed", error=message)
        finally:
            watchdog.LIVE.listen(None)
            try:
                _close(box, owner, run, writer or box.store, started=True)
            finally:
                if writer is not None:
                    writer.db.close()
        if not run.get("source_run"):
            answers.watch_after_run(box)

    runs.launch(
        box, run, work, task="form_fill", on_start_failure=lambda: _close(box, owner, run, box.store, started=False)
    )


def _blocked_visit(entry, recording_id, prior):
    return {
        "job_id": entry.id,
        "source_job_id": prior.get("job_id"),
        "recording_id": recording_id,
        "run_id": prior.get("run"),
        "reason": prior.get("reason", "resume_existing"),
        "next": "Inspect the existing run with get_form_fill_gate and resume_form_fill; no new visit started",
    }


def form_fill_status(box: ToolContext) -> dict:
    """Progress of the current or last form-fill run (it never submits): per job the state, the status (filled,
    incomplete, gate, tab_lost, readback_failed, system_error), the filling agent's own result, how many fields
    were read back, the page folder, the recording id, the automatic checks and notes (contact details masked);
    the jobs not visited because they were recorded before (`skipped`), and the paths of feasibility.md and,
    once the run is done, summary.md. `open_answers`, when present: open answers waiting for the applicant's
    final or questions waiting for the applicant (see open_answer_pairs)."""
    run = box._form_fill_run
    hint = answers.pairs_hint(box)
    if run is None:
        return {"status": "idle", **({"open_answers": hint} if hint else {})}
    jobs = []
    for item in run["jobs"]:
        outcome = item["outcome"]
        jobs.append(
            {
                "n": item["n"],
                "job_id": item["job_id"],
                "company": item["company"],
                "title": item["title"],
                "state": item["state"],
                "status": outcome.status if outcome else None,
                "agent_result": outcome.agent_result if outcome else None,
                "fields": outcome.fields if outcome else 0,
                "page_dir": outcome.page_dir if outcome else None,
                "checks": dict(outcome.checks) if outcome else {},
                "notes": list(outcome.notes) if outcome else [],
                "recording_id": item.get("recording_id"),
            }
        )
    return {
        "run_id": run["run_id"],
        "status": run["status"],
        "error": run["error"],
        "list": run["list"],
        "feasibility": run["feasibility"],
        "personal_tabs": run.get("personal_tabs", []),
        "personal_tabs_checked": run.get("personal_tabs_checked", True),
        "summary": run.get("summary"),
        "skipped": run.get("skipped", []),
        "blocked": run.get("blocked", []),
        "jobs": jobs,
        **({"open_answers": hint} if hint else {}),
    }
