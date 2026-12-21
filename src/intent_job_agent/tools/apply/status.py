"""Stop an active run and report progress, holds, interruptions and weekly outcomes."""

import time
from datetime import date, timedelta
from urllib.parse import urlparse

from ...applications import apply_coordination, apply_fill
from ...browser import monitor, watchdog
from ..context import ToolContext, _running, resuming_jobs
from . import answers, phases, runs
from .gates import GATE_REPLIES


def stop_applying(box: ToolContext) -> dict:
    """Stop the apply step or the resume running now. It never submits anything: jobs
    not started yet stay as they are (pending, or held for a resume); the job in progress, when the form-fill
    module fills it (it stops before submit), is ended now and goes back where it was, with no attempt recorded;
    one being auto-submitted finishes first, so a submission is never cut off halfway. Poll apply_status until
    it is no longer running. It also ends the watch of filled tabs for the applicant's finals, if one runs (the
    pairs go on waiting)."""
    runs.recover(box)  # a step that ended, or one a stopped server left, is closed first
    watched = answers.end_watch(box, wait=False)
    run = box._apply_run
    if not _running(run):
        message = "现在没有在跑的一步" + ("；也不再看填好的标签页里的开放题了" if watched else "")
        return {"stopped": False, "message": message, **({"open_answers_watch": "stopped"} if watched else {})}
    run["stop"] = run["stop"] or time.time()
    waiting = next((item for item in run["jobs"] if item["state"] == "needs_you"), None)
    if waiting is not None:  # no agent runs while a live re-run waits for the user
        name = f"第 {waiting['n']} 个（{waiting['company'] or waiting['title']}）"
        job = {key: waiting[key] for key in ("n", "job_id", "company", "title")}
        return {
            "stopped": True,
            "current": {**job, "ended_now": True},
            "message": f"{name}在等你处理：不再等了，它留在等你处理的清单上，标签页留着；没开始的都不做了。",
        }
    current = next((item for item in run["jobs"] if item["state"] == "running"), None)
    if current is None:
        return {"stopped": True, "current": None, "message": "这一步停下了：没开始的岗位都不做了。"}
    name = f"第 {current['n']} 个（{current['company'] or current['title']}）"
    live = watchdog.LIVE.view()
    mine = live is not None and live["job_id"] == current["job_id"] and live["started"] >= current["started"]
    if mine and live["state"] == "ended":
        ended, message = True, f"{name}的 agent 已经结束，收完尾就停；没开始的都不做了。"
    else:
        # A stop-before-submit agent is ended now; an auto-submitting one that already runs finishes; one that
        # has not started never starts.
        result = watchdog.LIVE.stop(current["job_id"])
        ended = result != "running"
        if result == "running":
            minutes = round(box.settings.apply.job_timeout_seconds / 60)
            message = f"{name}正在自动提交，等它做完再停（最多 {minutes} 分钟），免得打断提交；没开始的都不做了。"
        elif result == "stopped":
            message = f"{name}停在提交前：已经结束它的填表 agent，它回到原来的状态；没开始的都不做了。"
        else:
            message = f"{name}的 agent 还没起来，不会再起，它回到原来的状态；没开始的都不做了。"
    job = {key: current[key] for key in ("n", "job_id", "company", "title")}
    return {"stopped": True, "current": {**job, "ended_now": ended}, "message": message}


def apply_status(box: ToolContext, skydive: bool = False) -> dict:
    """Progress of the current apply step. Finished results go to the apply list (waiting: filled and stopped
    before submit, for the user to check and submit in the open tab). A job filled by the form-fill module
    (`via: form_fill`) has its conclusion, the numbered list of what the user has to do (`todo`, the first item
    is the one-line verdict) and its report; the step has the form-fill run's summary.md. Includes a checklist
    of other sites opened and emails sent, and, once the step is done, the next step's summary for
    start_applying. With skydive=true return only structured, action-oriented blocker feedback, without
    site text, questions, answers, URLs or logs."""
    status = status_snapshot(box)
    return apply_coordination.progress(status) if skydive else status


def status_snapshot(box: ToolContext) -> dict:
    if box.settings.execution_mode == "local_only":
        return {"status": "idle", "execution_mode": "local_only", "held": _held_view(box), "next": None}
    other = runs.recover(box)
    run = box._apply_run
    status = _idle_status(box) if run is None else _run_status(box, run)
    held = _held_view(box)
    status.update(held=held, held_count=_held_count(held))
    if hint := answers.pairs_hint(box):
        status["open_answers"] = hint
    if other is not None:
        status["other_session"] = runs.other_view(other)
    return status


def _idle_status(box: ToolContext) -> dict:
    """Reconstruct pending work even when the process that started a batch has exited."""
    status = {"status": "idle", "next": None}
    latest = box.store.latest_apply_batch()
    if latest is not None:
        data = phases.settle(box, latest)
        status["next"] = runs.pending_step(box, latest, data)
        if status["next"] and data.get("material_mode") == "qianqian":
            status.update(next=None, batch_id=latest)
            setup = box.get_apply_setup(materials_only=True, selection_id=data.get("selection_id"))
            status["skydive"] = setup.get("skydive") or {
                "blockers": [apply_coordination.issue("material_mode", "materials")]
            }
        notice = runs.interrupted_notice(box, latest, data)
        if notice:
            status["notice"] = notice
    return status


def _job_status(item: dict, run_id: str | None) -> dict:
    outcome = item["outcome"]
    row = {
        "n": item["n"],
        "job_id": item["job_id"],
        "title": item["title"],
        "company": item["company"],
        "mode": item["mode"],
        "via": item["via"],
        "state": item["state"],
        "result": outcome.status if outcome else None,
        "reason": outcome.reason if outcome else None,
        "notes": list(outcome.notes) if outcome else [],
        "chrome_use": list(getattr(outcome, "chrome", ()) or ()),
        **runs.activity(item),
    }
    if item["via"] == "form_fill":
        row.update(
            {
                "conclusion": getattr(outcome, "conclusion", None),
                "todo": list(getattr(outcome, "todo", ())),
                "report": getattr(outcome, "report", None),
                "run_id": run_id,
                "recording_id": getattr(outcome, "recording_id", None),
            }
        )
    return row


def _next_step(box: ToolContext, run: dict) -> tuple[dict | None, dict]:
    upcoming, data = None, {}
    # A resume has no batch step of its own: its jobs' batches say what comes next.
    batches = [run["batch_id"]] if run["phase"] != "resume" else [item["batch_id"] for item in run["jobs"]]
    for batch_id in dict.fromkeys(batches):
        settled = phases.settle(box, batch_id)
        data = data or settled
        phase = phases.next_phase(settled) if run["status"] != "running" else None
        if phase and upcoming is None:
            upcoming = {
                "batch_id": batch_id,
                "phase": phase,
                "summary": phases.phase_summary(box, batch_id, settled, phase),
            }
            data = settled
    return upcoming, data


def _run_status(box: ToolContext, run: dict) -> dict:
    jobs = [_job_status(item, run["run_id"]) for item in run["jobs"]]
    checklist = [
        {"job_id": item["job_id"], "other_sites": list(outcome.other_sites), "emails": list(outcome.emails)}
        for item in run["jobs"]
        if (outcome := item["outcome"]) and (outcome.other_sites or outcome.emails)
    ]
    upcoming, data = _next_step(box, run)
    status = {
        "batch_id": run["batch_id"],
        "phase": run["phase"],
        "status": run["status"],
        "stopping": run["status"] == "running" and bool(run.get("stop")),
        "error": run["error"],
        "run_id": run["run_id"],
        "summary": run["summary"],
        "jobs": jobs,
        "checklist": checklist,
        "next": upcoming,
        "void": bool(data.get("void")),
    }
    needs_you = _needs_you_view(box, run)
    if needs_you is not None:
        status["needs_you"] = needs_you
    used = [f"第 {row['n']} 个岗位运行时{line}" for row in jobs for line in row["chrome_use"]]
    if used:
        status["chrome_warning"] = (
            f"{monitor.CHROME_USE}：{'；'.join(used)}。一步在跑时请不要用这个 Chrome；要用就先说“停下”。"
        )
    if notice := _run_notice(box, run, data):
        status["notice"] = notice
    return status


def _run_notice(box: ToolContext, run: dict, data: dict) -> str | None:
    stopped = (data.get("void_reason") or {}).get("job_id")
    if run["phase"] == "resume" and run.get("stopped"):
        return (
            f"The form-fill module may have submitted {run['stopped']} (the page said the application was "
            "received), so this resume stopped (可能已提交). Open its tab first; if it was not submitted, mark it "
            "pending again."
        )
    elif stopped:
        return (
            f"The form-fill module may have submitted {stopped} (the page said the application was received), "
            "so this step stopped and the batch is void (可能已提交). Open its tab first; if it was not "
            "submitted, mark it pending again."
        )
    elif data.get("void"):
        return "Nothing in the first step worked, so this batch is void; fix the problem and prepare a new batch."
    elif data.get("review_holds"):
        return (
            f"第一步还在等 {phases.waiting_on(box, data)} 处理完：其中一个接着做成了（填好或交上），就能开始第二步；"
            "都处理完还是一个都没成，这一批作废。"
        )
    return None


def _held_view(box: ToolContext) -> list[dict]:
    """The jobs held at a gate, from the database, so they are listed after a restart
    too: where each one stopped, what the user has to do, and how it goes on once the user is done."""
    rows = []
    resuming = resuming_jobs(box)
    for hold in box.store.holds():
        job = box.store.job(hold["job_id"])
        item = next((j for j in box.store.apply_batch(hold["batch_id"])["jobs"] if j["job_id"] == hold["job_id"]), {})
        rows.append(
            {
                "batch_id": hold["batch_id"],
                "n": hold["n"],
                "job_id": hold["job_id"],
                "title": item.get("title") or job.title,
                "company": item.get("company") or job.company,
                "gate": apply_fill.GATE_TEXT.get(hold["reason"], hold["reason"]),
                "site": urlparse(hold["tab_url"] or job.url or "").hostname,
                "todo": hold["note"],
                "then": "自动提交" if hold["mode"] == "submit" else "原页接续并停在提交前",
                "times": hold["times"],
                "interrupted": hold["resuming"] and hold["job_id"] not in resuming,
                "held_at": hold["held_at"],
                "tab_open": bool(hold["tab_id"] and hold["generation"]),  # can be taken over
            }
        )
    return rows


def _held_count(rows: list[dict]) -> dict[str, int]:
    """How many jobs the gate list holds of each kind."""
    counts: dict[str, int] = {}
    for row in rows:
        counts[row["gate"]] = counts.get(row["gate"], 0) + 1
    return counts


def _needs_you_view(box: ToolContext, run: dict) -> dict | None:
    """The job a live re-run of the gate list waits at now, or None."""
    item = next((item for item in run["jobs"] if item["state"] == "needs_you"), None)
    if item is None:
        return None
    waiting = item["waiting"]
    waited = box.clock() - waiting["since"]
    return {
        "n": item["n"],
        "job_id": item["job_id"],
        "title": item["title"],
        "company": item["company"],
        "gate": apply_fill.GATE_TEXT.get(waiting["gate"], waiting["gate"]),
        "site": waiting["site"],
        "todo": waiting["todo"],
        "waited_seconds": int(waited),
        "seconds_left": max(0, int(box.settings.apply.gate_wait.timeout_seconds - waited)),
        "replies": dict(GATE_REPLIES),
    }


def apply_stats(box: ToolContext, week: str | None = None) -> dict:
    """The done standard's numbers from the attempt log: for one week (Monday to Sunday, local
    time; `week` is its Monday, YYYY-MM-DD) or, without `week`, this week and last week. Submitted, failed
    (allowed reasons and those to fix, by count), success rate and excluded attempts. `met` means only the
    quantity/rate thresholds. `assessment` separately reports fixable failures and full B acceptance as
    not_met or unverified; user time and two-week acceptance evidence are not collected/verified here.
    Even two numeric passing weeks do not prove B acceptance. Show `line` as returned."""
    if week is not None:
        weeks = [apply_fill.week_start(week)]
    else:
        today = date.today()
        monday = today - timedelta(days=today.weekday())
        weeks = [monday, monday - timedelta(days=7)]
    attempts = box.store.apply_attempts()  # tz None: local time per attempt, across daylight saving changes
    return {"weeks": [apply_fill.week_stats(attempts, w, None, box.settings.apply.done) for w in weeks]}
