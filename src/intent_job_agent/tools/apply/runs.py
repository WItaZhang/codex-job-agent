"""Own, close and recover application runs without repeating uncertain submissions."""

import threading
import time
from collections.abc import Callable
from datetime import datetime
from typing import Literal

from ... import applypilot_bridge
from ...applications import apply_fill, open_answer_pairs
from ...browser import notify, watchdog
from ...domain import InvariantError
from ...network_dreaming import batch_status, batch_work
from ...store import Store
from ..context import ToolContext, _running
from . import answers, phases, session


def _is_watch(run_id: str | None) -> bool:
    """Whether an apply_running row's run is a watch of filled tabs: it only reads."""
    return str(run_id or "").startswith(open_answer_pairs.WATCH_PREFIX)


def _clock(at: float | None) -> str | None:
    """A time as apply_status shows it: local, to the second."""
    return datetime.fromtimestamp(at).isoformat(timespec="seconds") if at else None


INTERRUPTED_NOTE = "工具服务在这个岗位做到一半时停了，agent 可能已经交过：请先在投递用的 Chrome 里看它交上了没有"


INTERRUPTED_PENDING = "工具服务在这个岗位做到一半时停了；它停在提交前、没有提交，已退回待投"


REMINDER = (
    "这一步在跑时，请不要用投递用的 Chrome：不开新标签页、不关它的标签页、不在里面点。agent 和你共用它，用了会打乱"
    "这一步。要用就先说“停下”。"
)


def sync_apply_results(box: ToolContext) -> None:
    """Close this server's step or resume if it has ended and its thread could not close it itself."""
    if box._apply_run is not None:
        _close_run(box, box._apply_run, box.store)


def _close_run(box: ToolContext, run: dict, store: Store) -> None:
    """Close an ended step or resume once, from whichever thread gets there first: its own at its end, or the next
    tool call when that one could not. The batch step is closed - done, stopped by the user or broken;
    results are already recorded - and this server's apply_running row goes with it, in one transaction. A resume
    has no batch step of its own: the first step's verdict is read when asked (_settle)."""
    with run["lock"]:
        if run.get("closed") or run["status"] == "running":
            return
        with store.exclusive():
            if run["phase"] != "resume":
                data = store.apply_batch(run["batch_id"])
                outcomes = [item["outcome"] for item in run["jobs"] if item["outcome"]]
                apply_fill.close_step(
                    data,
                    run["phase"],
                    broke=run["status"] == "failed",
                    worked=any(apply_fill.worked(outcome.status) for outcome in outcomes),
                    held=[
                        item["job_id"] for item in run["jobs"] if item["outcome"] and item["outcome"].status == "held"
                    ],
                    maybe=run.get("stopped"),
                )
                store.save_apply_batch(run["batch_id"], data.pop("day"), data)
            store.end_activity(session.process_owner(box), run_id=run["activity_id"], outcome=batch_status(run))
        run["closed"] = True


def record_agents(box: ToolContext, writer: Store) -> None:
    """Each agent this step or resume starts goes into its apply_running row by pid and start time, so a server
    that takes over after a restart ends it by identity, whatever its command line."""
    owner = session.process_owner(box)

    def record(pid: int) -> None:
        started = next(iter(watchdog.identify([pid])), (pid, None))[1]
        writer.activity_agent(owner, pid, started)

    watchdog.LIVE.listen(record)


def launch(
    box: ToolContext,
    run: dict,
    work: Callable[[], None],
    *,
    task: Literal["apply", "resume", "form_fill"],
    on_start_failure: Callable[[], None],
) -> None:
    """A job can start only after its journal opens. Close the reservation if either startup step fails."""
    try:
        tracked = batch_work(
            box.data_dir,
            task,
            work,
            batch=run.get("batch_id"),
            continuation=run.get("source_run"),
            run=run,
            activity=box.store.activity(),
        )
        background = box.form_fill_in_background if task == "form_fill" else box.apply_in_background
        if background:
            name = task.replace("_", "-") + ("-resume" if run.get("source_run") else "")
            threading.Thread(target=tracked, name=f"intent-agent-{name}", daemon=True).start()
            return
    except Exception as error:
        # Database closure also queues the journal outcome. Never depend on the failing journal to free Chrome.
        run["status"] = "failed"
        run["error"] = f"Application worker could not start ({type(error).__name__})"
        on_start_failure()
        raise InvariantError(run["error"]) from None
    tracked()


def undo_start(
    box: ToolContext, owner: tuple[int, str], activity_id: str, batch_id: str | None, phase: str | None
) -> None:
    """A start that broke before its thread ran: the step is proposed again and the row goes."""
    with box.store.exclusive():
        if batch_id is not None:
            data = box.store.apply_batch(batch_id)
            data["phases"][phase] = "proposed"
            box.store.save_apply_batch(batch_id, data.pop("day"), data)
        box.store.end_activity(owner, run_id=activity_id)


def _agent_marks(box: ToolContext) -> list[str]:
    """What an agent of this data folder has on its command line: its MCP config (apply_bridge.run_application)."""
    stage = applypilot_bridge.staging_dir(box.data_dir, box.settings).resolve()
    return [f"--mcp-config {stage / name}" for name in (".mcp-apply-0.json", ".mcp-form-fill-0.json")]


def _owns_activity(box: ToolContext, row: dict) -> bool:
    """Two toolboxes can share a process. The reservation, not the PID alone, identifies a run.

    Normal completion can race with recovery. Keep its slot until closed. Do not take a run's lock
    here while holding the database transaction, as the closer takes them in the opposite order.
    """
    if row["kind"] == "form_fill":
        if answers.own_watch(box, row):
            return True
        run, key = box._form_fill_run, "run_id"
    else:
        run, key = box._apply_run, "activity_id"
    return run is not None and not run.get("closed") and run.get(key) == row["run_id"]


def recover(box: ToolContext) -> dict | None:
    """Close abandoned work, returning the reservation of another live session, if any."""
    box.settings.require_external("recovery")
    sync_apply_results(box)
    try:
        me = session.process_owner(box)
    except InvariantError:  # Unknown process identity is never evidence of a crash.
        return None
    with box.store.exclusive():
        row = box.store.activity()
        if row is not None:
            owner = (row["owner_pid"], row["owner_started"])
            if owner != me or not _owns_activity(box, row):
                if watchdog.alive(*owner):
                    return row
                watchdog.kill_agent(row["agent_pid"], row["agent_started"])
                watchdog.kill_orphans(_agent_marks(box))
                if row["kind"] == "step":
                    close_interrupted(box, row["batch_id"], row["phase"], row)
                box.store.end_activity(owner, run_id=row["run_id"], outcome="interrupted")
            if row["kind"] == "form_fill":
                return None  # Standalone fill never closes application phases.
        _close_unowned_phases(box)
    return None


def _close_unowned_phases(box: ToolContext) -> None:
    """Older databases can have running phases without a reservation."""
    row = box.store.activity()
    active = {(row["batch_id"], row["phase"])} if row else set()
    run = box._apply_run
    if _running(run):
        active.add((run["batch_id"], run["phase"]))
    left = [phase for phase in box.store.running_phases() if phase not in active]
    if left:
        watchdog.kill_orphans(_agent_marks(box))
    for batch_id, phase in left:
        close_interrupted(box, batch_id, phase, None)


def close_interrupted(box: ToolContext, batch_id: str, phase: str, row: dict | None) -> None:
    """A step a stopped tool server left running. The job it was on, still pending:
    an auto-submitted one may have been sent, so it waits for the user (held, interrupted); one that stops before
    submit goes back to the list. Then the step is closed from the attempts it recorded, as a finished one is."""
    data = box.store.apply_batch(batch_id)
    if data["phases"].get(phase) != "running":
        return
    cut = {"phase": phase, "job_id": None, "held": False, "at": datetime.now().isoformat(timespec="seconds")}
    job_id = row["job_id"] if row else None
    if job_id and box.store.applications().get(job_id, {}).get("status") == "pending":
        attempt = {"batch_id": batch_id, "phase": phase, "mode": row["mode"], "via": row["via"]}
        attempt["reason"] = "interrupted"
        if row["mode"] == "submit":
            n = next((job["n"] for job in data["jobs"] if job["job_id"] == job_id), None)
            hold = {
                **{key: attempt[key] for key in ("batch_id", "phase", "mode", "via", "reason")},
                **{"n": n, "note": INTERRUPTED_NOTE, "tab_id": None, "tab_url": None, "times": 1},
            }
            box.store.record_application_result(
                job_id, "held", f"interrupted；{INTERRUPTED_NOTE}", attempt=attempt, hold=hold
            )
        else:
            box.store.record_application_result(
                job_id, "pending", f"interrupted；{INTERRUPTED_PENDING}", attempt=attempt
            )
        cut.update(job_id=job_id, held=row["mode"] == "submit")
    attempts = [a for a in box.store.apply_attempts() if a["batch_id"] == batch_id and a["phase"] == phase]
    applications = box.store.applications()
    held = [
        job["job_id"]
        for job in phases.phase_jobs(data, phase)
        if applications.get(job["job_id"], {}).get("status") == "held"
        and (box.store.hold(job["job_id"]) or {}).get("batch_id") == batch_id
    ]
    apply_fill.close_step(
        data,
        phase,
        broke=False,
        worked=any(apply_fill.worked(a["status"]) for a in attempts),
        held=held,
        maybe=next((a["job_id"] for a in attempts if a["reason"] == "maybe_submitted"), None),
    )
    data["interrupted"] = cut
    box.store.save_apply_batch(batch_id, data.pop("day"), data)


def require_idle(box: ToolContext) -> None:
    if _running(box._form_fill_run):
        raise InvariantError("A form-fill run is using the applying Chrome; wait for it (form_fill_status)")
    if _running(box._apply_run):
        raise InvariantError("An apply step or a resume is still running; check apply_status")


def refuse_other_session(box: ToolContext) -> None:
    """Nothing starts while another session runs a step, a resume or a fill. A watch of filled tabs only reads,
    so it makes way: this server's own ends first, another session's coordination row is given up (its next
    read finds that it no longer owns the Chrome and ends)."""
    session.process_owner(box)  # a server that cannot tell who it is starts nothing
    answers.end_watch(box)
    other = recover(box)
    if other is not None and other["kind"] == "form_fill" and _is_watch(other.get("run_id")):
        box.store.end_activity((other["owner_pid"], other["owner_started"]), run_id=other["run_id"])
        other = recover(box)
    if other is not None:
        raise InvariantError(other_view(other)["message"] + "；等它做完，或者在那个会话里说“停下”")


def other_view(row: dict) -> dict:
    """Another session's tool server runs a step or a resume."""
    since = datetime.fromisoformat(row["since"]).astimezone().strftime("%H:%M")
    what = "接着做"
    if row["kind"] == "form_fill" and _is_watch(row.get("run_id")):
        what = f"读回开放题定稿 {row['run_id']}（只读，开始新的一步时会让出来）"
    elif row["kind"] == "form_fill":
        what = f"独立填表 {row['run_id']}"
    elif row["kind"] != "resume":
        what = f"批次 {row['batch_id']} 的{apply_fill.STEP_NAMES[row['phase']]}"
    return {
        "kind": row["kind"],
        "run_id": row.get("run_id"),
        "batch_id": row["batch_id"],
        "phase": row["phase"],
        "job_id": row["job_id"],
        "since": row["since"],
        "message": f"另一个会话的工具服务正在运行：{what}（从 {since} 起）",
    }


def pending_step(box: ToolContext, batch_id: str, data: dict) -> dict | None:
    """The batch's next step, offered only while every one of its jobs is still pending: after a restart the second
    step is not lost."""
    phase = phases.next_phase(data)
    if phase is None:
        return None
    applications = box.store.applications()
    if any(applications.get(job["job_id"], {}).get("status") != "pending" for job in phases.phase_jobs(data, phase)):
        return None
    return {"batch_id": batch_id, "phase": phase, "summary": phases.phase_summary(box, batch_id, data, phase)}


def interrupted_notice(box: ToolContext, batch_id: str, data: dict) -> str | None:
    """What apply_status says, while idle, about a step a stopped tool server cut short. Once the job it held is
    dealt with (the user said it was sent, gave it up, or it was resumed), nothing,
    and the batch forgets it."""
    cut = data.get("interrupted")
    if not cut:
        return None
    if cut.get("held") and box.store.applications().get(cut.get("job_id"), {}).get("status") != "held":
        with box.store.exclusive():
            fresh = box.store.apply_batch(batch_id)
            fresh.pop("interrupted", None)
            box.store.save_apply_batch(batch_id, fresh.pop("day"), fresh)
        return None
    step = apply_fill.STEP_NAMES[cut["phase"]]
    job = next((job for job in data["jobs"] if job["job_id"] == cut.get("job_id")), None)
    if job is None:
        return f"上次{step}做到一半时工具服务停了：已经记下的结果都在，没做的岗位留在待投。"
    name = f"第 {job['n']} 个（{job['company'] or job['title']}）"
    what = "它停在提交前、没有提交，已退回待投"
    if cut.get("held"):
        what = "它可能已经交过，列在等你处理里，请先看标签页"
    return f"上次{step}做到{name}时工具服务停了：{what}；没做的岗位留在待投。"


def stopped(outcome) -> bool:
    """A job the user's stop ended before it was done: it goes back where it was."""
    return (
        outcome is not None
        and outcome.status == "pending"
        and outcome.reason in ("stopped", "browser_identity_lost_before_launch", "network_paused")
    )


def ended(box: ToolContext, run: dict, writer: Store | None) -> None:
    """The end of a step's or a resume's thread, however it ended: never left running, a stop still waiting for an
    agent forgotten, and the one notification. Without its own
    connection (`writer` could not be opened), the next tool call closes the run."""
    if run["status"] == "running":  # something other than an Exception stopped the thread
        run["status"], run["error"] = "failed", run["error"] or "the apply thread stopped unexpectedly"
    watchdog.LIVE.disarm()
    watchdog.LIVE.listen(None)
    try:
        if writer is not None:
            _close_run(box, run, writer)  # closes the step and frees the slot without waiting
    except Exception:  # noqa: BLE001 - the next tool call closes it (_sync_apply_results)
        pass
    finally:
        if writer is not None:
            writer.db.close()
        _notify(box, run)
        answers.watch_after_run(box)  # the filled tabs' open answers wait for the applicant's finals


def activity(item: dict) -> dict:
    """When a job of the step started, ended and last did anything: the agent's last
    output while it runs, the time it quit while its tab is read back, the job's end once it is done."""
    last = item.get("finished") or item.get("started")
    view = {"started": _clock(item.get("started")), "finished": _clock(item.get("finished"))}
    if item["state"] == "running":
        live = watchdog.LIVE.view()
        mine = live is not None and live["job_id"] == item["job_id"] and live["started"] >= item["started"]
        if mine:
            last = live["last"]
        view.update(agent_alive=bool(mine and live["alive"]), quiet_seconds=int(time.time() - last))
    view["last_activity"] = _clock(last)
    return view


def _notify(box: ToolContext, run: dict) -> None:
    """One notification when a step or a resume ends and something waits for the user: the held jobs by number,
    company and gate, and how many forms are filled. Never stops the run."""
    done = [item for item in run["jobs"] if item["outcome"]]
    held = [
        (item["n"], item["company"] or item["title"], item["outcome"].reason)
        for item in done
        if item["outcome"].status == "held"
    ]
    waiting = sum(1 for item in done if item["outcome"].status == "waiting")
    text = notify.notice(held, waiting, apply_fill.STEP_NAMES[run["phase"]])
    if text is None:
        return
    notifier = box.notifier or (notify.mac if box.settings.apply.notify else None)
    try:
        if notifier:
            notifier(*text)
    except Exception:  # noqa: BLE001 - a notification never stops applying; the chat lists everything
        pass
