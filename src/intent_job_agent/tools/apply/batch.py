"""Freeze eligible pending jobs and show the exact next step before execution."""

from ... import materials
from ...applications import apply_coordination
from ...applications.applicant import Applicant
from ...domain import InvariantError
from ...store import new_id
from .. import shortlist
from ..context import ToolContext, _day
from . import applicants, phases, runs


def _link_problems(box: ToolContext, jobs: list[dict]) -> list[dict]:
    """Jobs the form-fill list would refuse: their link is not https."""
    problems = []
    for job in jobs:
        url = box.store.job(job["job_id"]).url or ""
        if not url.startswith("https://"):
            problems.append({"job_id": job["job_id"], "problem": "链接不是 https，填表清单不收；用 exclude 去掉它"})
    return problems


def batch_view(box: ToolContext, batch_id: str) -> dict:
    data = phases.settle(box, batch_id)
    phase = phases.next_phase(data)
    jobs = [{**job, "letter": box.files.letter_state(job["job_id"])} for job in data["jobs"]]
    view = {
        "batch_id": batch_id,
        "day": data["day"],
        "jobs": jobs,
        "missing_letters": [job["job_id"] for job in jobs if job["letter"] == "missing"],
        "problems": _link_problems(box, jobs),
        "phase": phase,
        "summary": phases.phase_summary(box, batch_id, data, phase) if phase else None,
    }
    if data.get("material_mode") == "qianqian":
        sid = data.get("selection_id")
        report = box.get_apply_setup(materials_only=True, selection_id=sid)["skydive"]
        for job_id in view["missing_letters"]:
            report["blockers"].append(
                apply_coordination.issue("missing_letter", "preparation", job_id=job_id, batch_id=batch_id)
            )
        for problem in view["problems"]:
            report["blockers"].append(
                apply_coordination.issue("invalid_link", "preparation", job_id=problem["job_id"], batch_id=batch_id)
            )
        view.update(selection_id=sid, skydive=report)
    return view


def _named_items(box: ToolContext, listed: list[dict], only: list[str]) -> list[dict]:
    """Resolve named jobs against the pending list in the order the user gave them."""
    wanted = list(dict.fromkeys(only))
    if not wanted:
        raise InvariantError("Name at least one pending job")
    if len(wanted) > box.settings.apply.batch_size:
        raise InvariantError(f"A batch holds at most {box.settings.apply.batch_size} jobs")
    applications = box.store.applications()
    moved = [j for j in wanted if applications.get(j, {}).get("status", "pending") != "pending"]
    if moved:
        raise InvariantError(f"Jobs {moved} are not pending; mark them pending first (mark_applications)")
    rows = {item["job_id"]: item for item in listed}
    absent = [j for j in wanted if j not in rows]
    if absent:
        raise InvariantError(f"Jobs {absent} are not on the apply list")
    return [rows[j] for j in wanted]


def _selection_rows(
    box: ToolContext, day: str | None, selection_id: str, exclude: list[str] | None
) -> tuple[str, list[dict]]:
    selection = box.store.apply_selection(selection_id)
    if day is not None and _day(day) != selection["day"]:
        raise InvariantError("selection_changed: selection belongs to another day")
    if set(exclude or []) - selection["jobs"].keys():
        raise InvariantError("selection_changed: cannot exclude unknown jobs")
    return selection["day"], shortlist.selected_rows(box, selection)


def _batch_jobs(box: ToolContext, applicant: Applicant, items: list[dict], review_first: int) -> list[dict]:
    jobs = []
    for n, item in enumerate(items, start=1):
        protected = applicants.protected_company(box, item["job_id"], applicant, item["companies"])
        mode = "careful" if protected else "submit"
        jobs.append(
            {
                "n": n,
                "job_id": item["job_id"],
                "title": item["title"],
                "company": item["company"],
                "companies": item["companies"],
                "mode": "review" if n <= review_first else mode,
                "protected": protected,
            }
        )
    return jobs


def prepare_apply_batch(
    box: ToolContext,
    day: str | None = None,
    size: int | None = None,
    exclude: list[str] | None = None,
    only: list[str] | None = None,
    stop_before_submit: bool | None = None,
    selection_id: str | None = None,
) -> dict:
    """Prepare pending jobs and a summary for start_applying. No browser or submission starts here.
    Use stop_before_submit=true for fill-only. With review_first=0, an ordinary batch may otherwise
    submit immediately when started. A selection_id limits the batch to that list and defaults to fill-only.
    Only pass false with separate, current submission authority. Protected or unknown companies stay fill-only.
    For missing_letters record the selected resume via save_cover_letter without text by default.
    Check problems and skydive.blockers. Use a positive size up to the batch limit and exclude to omit
    invalid links. For named jobs or retries, pass the pending IDs in `only` without size or exclude.
    Neither retry nor preparation grants permission. Protection is rechecked at execution."""
    runs.recover(box)
    applicant = box.files.ready_applicant()
    if size is not None and not 1 <= size <= box.settings.apply.batch_size:
        raise InvariantError("Specify a positive size within the configured batch limit")
    if only is not None and (exclude is not None or size is not None):
        raise InvariantError("Use only by itself, without size or exclude")
    if selection_id is not None:
        if not isinstance(applicant, materials.MaterialApplicant):
            raise InvariantError("material_mode: the selected list requires Qianqian mode")
        day, listed = _selection_rows(box, day, selection_id, exclude)
    else:
        day = _day(day)
        listed = shortlist.refresh_list(box, day)["jobs"]
    if only is not None:
        items = _named_items(box, listed, only)
    else:
        skip = set(exclude or [])
        items = [item for item in listed if item["job_id"] not in skip][: size or box.settings.apply.batch_size]
    if not items:
        raise InvariantError("No pending jobs on the apply list")
    fill_only = stop_before_submit if stop_before_submit is not None else selection_id is not None
    review_first = 0 if only is not None else box.settings.apply.review_first
    jobs = _batch_jobs(box, applicant, items, len(items) if fill_only else review_first)
    steps = {
        "review": "proposed" if any(job["mode"] == "review" for job in jobs) else "none",
        "rest": "proposed" if any(job["mode"] != "review" for job in jobs) else "none",
    }
    batch_id = new_id("batch")
    data = {"jobs": jobs, "phases": steps}
    if isinstance(applicant, materials.MaterialApplicant):
        data.update(material_mode="qianqian", selection_id=selection_id)
    box.store.save_apply_batch(batch_id, day, data)
    return batch_view(box, batch_id)
