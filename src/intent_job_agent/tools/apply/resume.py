"""Prepare and launch a continuation for jobs held at a gate."""

from ...applications import apply_fill
from ...domain import InvariantError
from ...form_fill import cli as form_fill_report
from ...form_fill import runner as form_fill
from ...form_fill.models import JobList
from ...store import Store
from .. import shortlist
from ..context import ToolContext, resuming_jobs
from . import applicants, execution, forms, gates, runner_inputs, runs, session
from .runs import REMINDER


def _resume_plan(box: ToolContext, job_ids: list[str], tabs: list[dict] | None, live: bool = False) -> dict:
    """Resume each exact held tab; only an intentionally closed tab may be reopened.
    Unknown identity, site changes and duplicate addresses stay held and appear in problems."""
    wanted = list(dict.fromkeys(job_ids))
    if not wanted:
        raise InvariantError("Name at least one held job to resume")
    holds = {job_id: box.store.hold(job_id) for job_id in wanted}
    missing = [job_id for job_id, hold in holds.items() if hold is None]
    if missing:
        raise InvariantError(f"Jobs {missing} are not held at a gate; only held jobs are resumed")
    running = resuming_jobs(box)
    items, problems = [], []
    same = shortlist.same_posting(box, box.store.applications())
    for job_id in wanted:
        hold = holds[job_id]
        job = box.store.job(job_id)
        shown = next((j for j in box.store.apply_batch(hold["batch_id"])["jobs"] if j["job_id"] == job_id), {})
        item = {
            "n": hold["n"],
            "job_id": job_id,
            "batch_id": hold["batch_id"],
            "title": shown.get("title") or job.title,
            "company": shown.get("company") or job.company,
            "mode": hold["mode"],
            "via": hold["via"],
            "interrupted": (hold["resuming"] and job_id not in running) or hold["reason"] == "interrupted",
            "gate": hold["reason"],
        }
        item["companies"] = list(
            dict.fromkeys((*shown.get("companies", []), *applicants.company_names(box, job_id, same.get(job_id, []))))
        )
        if item["mode"] == "submit" and (
            shown.get("mode") == "careful"
            or shown.get("protected")
            or applicants.protected_company(box, job_id, names=item["companies"])
        ):
            item.update(mode="careful", via="form_fill")
        target, count = gates.held_tab(hold, tabs)
        if count > 1:
            name = f"{item['n']} {item['company'] or item['title']}"
            problems.append({"job_id": job_id, "problem": f"{name}：同一个地址开着 {count} 个标签页，关掉多余的再恢复"})
            continue
        if problem := gates.resume_problem(hold, target, job.url):
            problems.append({"job_id": job_id, "problem": problem})
            continue
        item["tab"] = {"id": str(target["id"]), "url": str(target.get("url", ""))} if target else None
        items.append(item)
    minutes = box.settings.apply.gate_wait.timeout_seconds / 60 if live else None
    summary = _resume_summary(items, minutes) if items else None
    return {"items": items, "problems": problems, "summary": summary}


def _gate_list(box: ToolContext, job_ids: list[str] | None, gates: list[str] | None) -> list[str]:
    """The held jobs a re-run takes: the named ones, or the whole gate list (the four
    gates; an interrupted job only when named) in the order they stopped; `gates` keeps only those kinds."""
    if gates is not None:
        unknown = [gate for gate in gates if gate not in apply_fill.GATES]
        if unknown or not gates:
            raise InvariantError(f"Unknown gate kinds {unknown}: a gate is one of {list(apply_fill.GATES)}")
    holds = {hold["job_id"]: hold for hold in box.store.holds()}
    if job_ids is None:
        chosen = [job_id for job_id, hold in holds.items() if hold["reason"] in apply_fill.GATES]
    else:
        chosen = list(job_ids)
    if gates is not None:
        chosen = [job_id for job_id in chosen if holds.get(job_id, {}).get("reason") in gates]
    if not chosen:
        raise InvariantError("No held job on the gate list matches; nothing to resume or re-run")
    return chosen


def _resume_summary(items: list[dict], live_minutes: float | None = None) -> str:
    def name(item, where=None):
        cut = "上次工具服务中途停了" if item.get("gate") == "interrupted" else "上次接着做时中断"
        notes = [f"{cut}，可能已经交过，请先看标签页"] if item["interrupted"] else []
        notes += [where] if where else []
        return f"{item['n']} {item['company'] or item['title']}" + (f"（{'；'.join(notes)}）" if notes else "")

    submit = [item for item in items if item["mode"] == "submit"]
    refill = [item for item in items if item["mode"] != "submit"]
    parts = []
    if submit:
        names = "、".join(name(item, "回原标签页" if item["tab"] else "从岗位地址重开") for item in submit)
        parts.append(f"自动提交 {len(submit)} 个：{names}")
    if refill:
        names = "、".join(name(item, "回原标签页" if item["tab"] else "代码关闭后重新打开") for item in refill)
        parts.append(f"停在提交前 {len(refill)} 个：" + names)
    text = f"接着做 {len(items)} 个：" + "；".join(parts)
    if live_minutes is None:
        return text
    return f"在场重跑 {len(items)} 个（一个一个来，遇到门槛停在那一页等你，每次最多等 {live_minutes:g} 分钟）：{text}"


def open_tabs(box: ToolContext, browser) -> list[dict] | None:
    try:
        return browser.open_tabs()  # never starts Chrome: not running, no tabs to go back to
    except Exception:
        raise InvariantError("Cannot verify the original browser; no application was restarted") from None


def prepare_resume(
    box: ToolContext, job_ids: list[str] | None = None, gates: list[str] | None = None, live: bool = False
) -> dict:
    """Prepare a resume when actual evidence shows the gate was handled; no user approval phrase is required:
    All modes return to their exact original tab. Only a tab successfully closed by the runner is reopened.
    Reviewed and careful jobs continue with the form-fill module and stop before submit.
    `summary` is for resume_applying, exactly as shown; `problems` explains excluded jobs, including missing
    identity and duplicate addresses. Changes nothing.
    The gate list: without `job_ids`, every job held at one of the four gates, in the
    order they stopped; `gates` (captcha, login_issue, sso_required, email_verification) keeps only those kinds.
    `live=true` when the user is at the computer now and clears each gate as it comes: one job at a time, each
    one waits at its gate for the user; pass the same `live` to resume_applying."""
    runner_inputs.check_resume_source(box, job_ids)
    runs.recover(box)
    applicant = box.files.ready_applicant()
    wanted = _gate_list(box, job_ids, gates)
    plan = _resume_plan(box, wanted, open_tabs(box, session.open_browser(box, applicant)), live=live)
    return {
        "job_ids": [item["job_id"] for item in plan["items"]],
        "summary": plan["summary"],
        "live": live,
        "problems": plan["problems"],
        "jobs": [
            {key: item[key] for key in ("n", "job_id", "title", "company", "mode", "interrupted")}
            | {"own_tab": item["tab"] is not None}
            for item in plan["items"]
        ],
    }


def resume_applying(
    box: ToolContext, job_ids: list[str], summary: str, live: bool = False, unattended: bool = False
) -> dict:
    """Resume resolved gates under delegated authority, rechecking company protection: `job_ids` and `summary`
    exactly as prepare_resume gave them. One by one in the background, each result recorded as it comes: a held
    tab showing receipt keeps the legacy submitted_by_user code, with actor=unknown in audit; automatic jobs
    are submitted from their tab (checked first for an earlier submission); reviewed and careful ones are
    continued on their original tab and stop before submit. A job held a third time fails at its gate.
    Not while a step, a form-fill run or another resume runs. Poll apply_status.
    `live=true` (as prepared): a live re-run of the gate list; at each gate the job waits for the user
    (apply_status `needs_you`; tell the user which job and site), and gate_reply passes on what the user says.
    `unattended=true`: as in start_applying, a job stopped at a gate again has its tab closed."""
    runner_inputs.check_resume_source(box, job_ids)
    if live and unattended:
        raise InvariantError("A live re-run waits for the user, so it is never unattended: pass one of the two")
    runs.require_idle(box)
    runs.sync_apply_results(box)
    runs.refuse_other_session(box)
    applicant = box.files.ready_applicant()
    browser = session.open_browser(box, applicant)
    plan = _resume_plan(box, job_ids, open_tabs(box, browser), live=live)
    items = plan["items"]
    if [item["job_id"] for item in items] != list(job_ids) or summary != plan["summary"]:
        raise InvariantError("The summary does not match the jobs shown to the user; call prepare_resume again")
    no_letter = [item["job_id"] for item in items if not box.files.has_choice(item["job_id"])]
    if no_letter:
        raise InvariantError(f"Jobs {no_letter} have no cover letter")
    stamp = form_fill.new_run_id()
    list_path = runner_inputs.step_list(box, None, "resume", items, stem=f"resume-{stamp}")
    inputs = forms.checked_inputs(box, applicant, list_path)
    sheet = form_fill.instructions(inputs.answers, inputs.checklist, inputs.open_answers)
    entries = {entry.id: entry for entry in inputs.jobs.jobs}
    refill = [item["job_id"] for item in items if item["mode"] != "submit"]
    ctx = None
    if refill:
        ctx = forms.fill_context(box, applicant, inputs)
        form_fill.begin_feasibility(ctx, list_path, JobList(jobs=[entries[j] for j in refill]))
        (ctx.run_dir / form_fill_report.CONTINUATIONS_FILE).write_text("[]", encoding="utf-8")
    runner = session.application_runner(box, applicant)
    keys = ("n", "job_id", "batch_id", "title", "company", "companies", "mode", "via")
    run = execution.begin(
        box,
        [{key: item[key] for key in keys} for item in items],
        ctx,
        decision={"live": live, "unattended": unattended},
    )

    def process(writer: Store) -> None:
        retained = next((item for item in items if item["tab"]), None)
        if retained:
            browser.resume_chrome(writer.hold(retained["job_id"])["generation"])
        else:
            browser.ensure_chrome()
        continuation = gates.Continuation(
            box=box,
            writer=writer,
            run=run,
            redactor=inputs.redactor,
            browser=browser,
            runner=runner,
            sheet=sheet,
            entries=entries,
            ctx=ctx,
        )
        for item in execution.pending(box, run, writer):
            if live:
                outcome = continuation.live_one(item)
            else:
                outcome = continuation.resume_one(item)
                if unattended:
                    forms.unattended_close(item["job_id"], outcome, writer, browser)
            execution.finish_job(run, item, outcome)
            item["state"] = "skipped" if outcome is None else "stopped" if runs.stopped(outcome) else "done"

    execution.execute(box, run, ctx, inputs.redactor, process)
    return {
        "phase": "resume",
        "status": run["status"],
        "jobs": len(items),
        "form_fill_run": run["run_id"],
        "reminder": REMINDER,
    }
