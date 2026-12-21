"""Determine the next step of a batch, including review holds and exact summaries."""

from ...applications import apply_fill
from ..context import ToolContext


def next_phase(data: dict) -> str | None:
    phases = data["phases"]
    if phases["review"] == "proposed":
        return "review"
    if phases["review"] in ("done", "none") and phases["rest"] == "proposed" and not data.get("review_holds"):
        return "rest"
    return None


def settle(box: ToolContext, batch_id: str) -> dict:
    """The batch, after deciding a first step that ended with nothing but held jobs:
    one of them filled or submitted since, in this batch (the append-only attempt log, so a form the user later
    skipped still counts), lets the rest start; all of them done with and none worked voids the batch. A form of
    the batch that may have been submitted, in a resume too, voids it and never counts as worked."""
    data = box.store.apply_batch(batch_id)
    attempts = [row for row in box.store.apply_attempts() if row["batch_id"] == batch_id]
    maybe = next((row["job_id"] for row in attempts if row["reason"] == "maybe_submitted"), None)
    if maybe and not data.get("void"):  # a resumed form may have been submitted: as in a step
        data.pop("review_holds", None)
        data["void"], data["void_reason"] = True, {"why": "maybe_submitted", "job_id": maybe}
        if data["phases"]["rest"] == "proposed":
            data["phases"]["rest"] = "void"
        box.store.save_apply_batch(batch_id, data.pop("day"), data)
        return box.store.apply_batch(batch_id)
    waiting = data.get("review_holds")
    if not waiting:
        return data
    worked = any(row["job_id"] in waiting and apply_fill.worked(row["status"]) for row in attempts)
    applications = box.store.applications()
    if worked:
        data.pop("review_holds")
    elif not any(applications.get(job_id, {}).get("status") == "held" for job_id in waiting):
        data.pop("review_holds")
        data["void"] = True
        if data["phases"]["rest"] == "proposed":
            data["phases"]["rest"] = "void"
    else:
        return data
    box.store.save_apply_batch(batch_id, data.pop("day"), data)
    return box.store.apply_batch(batch_id)


def waiting_on(box: ToolContext, data: dict) -> str:
    numbers = {job["job_id"]: job["n"] for job in data["jobs"]}
    return "、".join(str(numbers[job_id]) for job_id in data.get("review_holds") or [])


def phase_jobs(data: dict, phase: str) -> list[dict]:
    wanted = {"review"} if phase == "review" else {"careful", "submit"}
    return [job for job in data["jobs"] if job["mode"] in wanted]


def phase_summary(box: ToolContext, batch_id: str, data: dict, phase: str) -> str:
    jobs = phase_jobs(data, phase)

    def names(items):
        return "、".join(job["company"] or job["title"] for job in items) or "无"

    if phase == "review":
        return (
            f"批次 {batch_id}：先投 {len(jobs)} 个，全部由填表模块填好、逐栏核对后停在提交前，由你检查后自己提交："
            f"{names(jobs)}"
        )
    submit = [job for job in jobs if job["mode"] == "submit"]
    stop = [job for job in jobs if job["mode"] == "careful"]
    return (
        f"批次 {batch_id}：接着投 {len(jobs)} 个；自动提交 {len(submit)} 个：{names(submit)}；"
        f"停在提交前（填表模块逐栏核对）{len(stop)} 个：{names(stop)}"
    )
