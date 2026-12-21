"""Shared lifecycle for a prepared step or a continuation, including failures before the first job."""

import threading
import time
from collections.abc import Callable, Iterator

from ...form_fill import cli as form_fill_report
from ...form_fill import runner as form_fill
from ...form_fill.redact import Redactor
from ...store import Store, new_id
from ..context import APPROVED_VIA, ToolContext
from . import answers, runs, session


def begin(
    box: ToolContext,
    jobs: list[dict],
    ctx: form_fill.RunContext | None,
    *,
    decision: dict,
    batch: tuple | None = None,
) -> dict:
    """Reserve the single browser slot and audit exactly the jobs about to run.

    A new step saves its batch in the same transaction. A continuation instead
    rechecks all of the original holds before claiming the slot.
    """
    batch_id, phase = batch[:2] if batch else (None, "resume")
    job_ids = [job["job_id"] for job in jobs]
    owner = session.process_owner(box)
    answers.end_watch(box)
    activity_id = new_id("run")  # Independent from the optional form-fill report ID.
    if batch:
        box.store.begin_activity(owner, "step", batch=batch, run_id=activity_id)
    else:
        box.store.begin_activity(owner, "resume", resume_jobs=job_ids, run_id=activity_id)
    try:
        box.store.record_decision(
            None,
            "apply" if batch else "resume",
            {**decision, "job_ids": job_ids, "approved_via": APPROVED_VIA},
        )
    except Exception:
        runs.undo_start(box, owner, activity_id, batch_id, phase if batch else None)
        raise

    run = {
        "activity_id": activity_id,
        "batch_id": batch_id,
        "phase": phase,
        "status": "running",
        "error": None,
        "run_id": ctx.run_id if ctx else None,
        "summary": None,
        "stopped": None,  # job id whose submission is uncertain
        "stop": None,  # time of a user stop or loss of browser identity
        "lock": threading.Lock(),
        "jobs": [{**job, "state": "queued", "outcome": None, "started": None, "finished": None} for job in jobs],
    }
    if not batch:
        run["reply"] = None
    box._apply_run = run
    return run


def pending(box: ToolContext, run: dict, writer: Store) -> Iterator[dict]:
    """Leave unstarted jobs untouched in the database when a previous job stops the run."""
    for item in run["jobs"]:
        if run["stopped"] or run["stop"]:
            item["state"] = "stopped"
            continue
        item["state"], item["started"] = "running", time.time()
        with writer.exclusive():
            writer.activity_job(session.process_owner(box), item["job_id"], item["mode"], item["via"])
            if run["phase"] == "resume":
                # A crash before the next job must leave queued holds untouched.
                writer.set_resuming([item["job_id"]], True)
        yield item


def finish_job(run: dict, item: dict, outcome) -> None:
    item["outcome"], item["finished"] = outcome, time.time()
    if not outcome:
        return
    if outcome.reason in {"browser_identity_lost_before_launch", "browser_identity_lost", "interrupted"} or (
        run["phase"] == "resume" and outcome.reason == "continuation_blocked"
    ):
        run["stop"] = run["stop"] or time.time()
    if outcome.reason == "maybe_submitted" and (item["via"] == "form_fill" or run["phase"] == "resume"):
        run["stopped"] = item["job_id"]


def execute(
    box: ToolContext, run: dict, ctx: form_fill.RunContext | None, redactor: Redactor, process: Callable[[Store], None]
) -> None:
    """Open the writer on the worker thread and always release the browser, even if opening SQLite fails."""

    def work():
        writer = None
        try:
            writer = Store(box.store.path, box.settings)
            runs.record_agents(box, writer)
            process(writer)
            if ctx and any(item["via"] == "form_fill" and item["started"] for item in run["jobs"]):
                form_fill.finish_feasibility(ctx)
                run["summary"] = str(form_fill_report.run_report(ctx.run_id, box.data_dir, box.settings))
            run["status"] = "stopped" if run["stop"] else "done"
        except Exception as error:
            run["error"] = redactor.mask(f"{type(error).__name__}: {error}")[:300]
            run["status"] = "failed"
        finally:
            runs.ended(box, run, writer)

    task = "resume" if run["phase"] == "resume" else "apply"
    runs.launch(box, run, work, task=task, on_start_failure=lambda: runs.sync_apply_results(box))
    if not box.apply_in_background:
        runs.sync_apply_results(box)
