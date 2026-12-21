"""Rank postings, persist one-off selections and report application state without creating labels."""

from pathlib import Path
from typing import Literal

from .. import applypilot_bridge
from ..domain import InvariantError, Job
from ..shortlist import apply_list, exports, ranking_html
from ..store import Store, new_id
from .context import ToolContext, _day, resuming_jobs
from .jobs import LEVEL_TEXT


def _company_name(job: Job) -> str:
    """A listing's company, or for a board that gives none (Talent.com) its only company tag, so that a merged row
    names its company and the careful list can match it."""
    if job.company.strip():
        return job.company.strip()
    tags = [tag.removeprefix("company.") for tag in job.tags if tag.startswith("company.")]
    return tags[0].replace("_", " ") if len(tags) == 1 else ""


def build_apply_list(
    box: ToolContext, day: str | None = None, limit: int | None = None, criteria: dict | None = None
) -> dict:
    """The apply list by the current intent: tagged open jobs it recommends plus jobs the user
    labelled want, never ones labelled reject; wanted first, then by score, each with why it is there and
    whether it is new today. One row per posting: listings of the same posting from other boards or cities
    are merged, with their places and links (`also`). Only postings whose listings are all pending are listed.
    Refreshes the daily JSON, CSV and ranking.html in the configured apply directory. Returns agreement,
    counts and the first `limit` rows. Use limit=0 to update files and get counts without a preview.
    For one spoken request use criteria={require: [dimension.key], exclude: [dimension.key], max_jobs: N}.
    Each field is optional. Require at least one tag filter. Returns a distinct selection_id for /apply,
    with separate files. It never changes intent, grants permission, or starts applying."""
    day = _day(day)
    filters = apply_list.Criteria.normalize(criteria, box.store.vocabulary()) if criteria is not None else None
    result = refresh_list(box, day, filters)
    limit = box.settings.apply_list.shown if limit is None else limit
    result["jobs"] = result["jobs"][:limit]
    return result


def refresh_list(box: ToolContext, day: str, filters: apply_list.Criteria | None = None) -> dict:
    """Persist and return the complete list. Only the host preview has a display limit."""
    listed = box.store.applications()
    pending = [
        p
        for p in apply_postings(box, listed, filters)
        if p.listed and all(listed.get(job.id, {"status": "pending"})["status"] == "pending" for job in p.listings)
    ]
    if filters:
        pending = pending[: filters.max_jobs]
    box.store.list_applications(
        [job.id for p in pending for job in (p.offered if filters else p.listings) if job.id not in listed], day
    )
    listed = box.store.applications()
    items = [_apply_item(box, n, posting, listed, day) for n, posting in enumerate(pending, start=1)]
    window = box.settings.apply_list.agreement_window_days
    rate = apply_list.agreement(box.store.current_intent(), box.store, box.settings, window).text()
    scope = {}
    if filters:
        sid = new_id("selection")
        scope = {"selection_id": sid, "criteria": filters.model_dump(exclude_none=True)}
        box.store.save_apply_selection(
            sid,
            {
                "day": day,
                "criteria": scope["criteria"],
                "jobs": {p.use.job.id: apply_list.fingerprint(p.use) for p in pending},
            },
        )
    files = exports.write_list(box.data_dir / box.settings.apply_list.dir, day, rate, items, scope)
    if filters:
        scope["next"] = {"skill": "/apply", "selection_id": sid, "stop_before_submit": True} if items else None
    else:
        html_path = Path(files["json"]).with_name("ranking.html")
        stage = applypilot_bridge.staging_dir(box.data_dir, box.settings) / "applypilot.db"
        ranking_html.write(html_path, day, pending, ranking_html.fetch_days(box.store, stage))
        files["html"] = str(html_path)
    return {
        "day": day,
        "agreement": rate,
        "pending": len(items),
        "new": sum(item["new"] for item in items),
        "files": files,
        "jobs": items,
        **scope,
    }


def selected_rows(box: ToolContext, selection: dict) -> list[dict]:
    """Validate the frozen candidates against today's actual tags, postings and states. Never promote new rows."""
    criteria = apply_list.Criteria.normalize(selection["criteria"], box.store.vocabulary())
    listed = box.store.applications()
    chosen = selection["jobs"]
    postings = apply_postings(box, listed, criteria, selected=chosen)
    current = {p.use.job.id: p for p in postings if p.listed}
    rows = []
    for job_id, digest in chosen.items():
        if listed.get(job_id, {}).get("status") != "pending":
            continue
        p = current.get(job_id)
        if (
            not p
            or apply_list.fingerprint(p.use) != digest
            or any(listed.get(j.id, {}).get("status", "pending") != "pending" for j in p.listings)
        ):
            raise InvariantError("selection_changed: rebuild the scoped list before continuing")
        rows.append(_apply_item(box, len(rows) + 1, p, listed, selection["day"]))
    return rows


def apply_postings(
    box: ToolContext,
    listed: dict[str, dict],
    criteria: apply_list.Criteria | None = None,
    *,
    selected: dict | None = None,
) -> list[apply_list.Posting]:
    """Every posting with a listing on the apply list or that could enter it: the candidates of the current
    intent plus the listings listed before or labelled want/reject."""
    labels, everything = box.store.labels(), box.store.jobs()
    jobs = [
        (job, box.store.effective_tags(job.id))
        for job in everything
        if box.store.is_tagged(job.id) and box.store.is_open(job)
    ]
    chosen = apply_list.candidates(box.store.current_intent(), jobs, labels, box.settings)
    known = set(listed) | {label.job_id for label in labels if label.value in ("want", "reject")}
    known -= {c.job.id for c in chosen}
    others = [(job, box.store.effective_tags(job.id)) for job in everything if job.id in known]
    prefer = box.files.has_choice if selected is None else selected.__contains__
    return apply_list.postings(chosen, others, labels, box.settings, prefer, criteria)


def same_posting(box: ToolContext, listed: dict[str, dict]) -> dict[str, list[str]]:
    """Each listing's posting, as the ids of all its listings."""
    return {job.id: [j.id for j in p.listings] for p in apply_postings(box, listed) for job in p.listings}


def _apply_item(box: ToolContext, n: int, posting: apply_list.Posting, listed: dict[str, dict], day: str) -> dict:
    best, job = posting.candidates[0], posting.use.job
    why = ["你标了想投"] if posting.wanted else []
    why += [f"{ref} {LEVEL_TEXT[level]}" for ref, level, _ in best.result.contributions]
    if best.result.below_salary_floor:
        why.append("薪资低于下限")
    also = [j.url for j in posting.offered if j.id != job.id and j.url and j.url != job.url]
    listings = (job, *posting.listings)  # raw names and every known company tag both protect
    named = [j.company.strip() for j in listings if j.company.strip()]
    companies = list(
        dict.fromkeys(
            named
            + [name for j in listings if (name := _company_name(j))]
            + [
                tag.removeprefix("company.").replace("_", " ")
                for j in listings
                for tag in box.store.effective_tags(j.id)
                if tag.startswith("company.")
            ]
        )
    )
    return {
        "n": n,
        "job_id": job.id,
        "new": min(listed[j.id]["first_listed"] for j in posting.listings if j.id in listed) == day,
        "wanted": posting.wanted,
        "title": job.title,
        "company": companies[0] if companies else "",
        "companies": companies,
        "location": ", ".join(posting.places),
        "url": job.url,
        "also": list(dict.fromkeys(also)),
        "why": why,
    }


def mark_applications(
    box: ToolContext,
    job_ids: list[str],
    status: Literal["pending", "applied", "skipped"],
    actor: Literal["user", "delegated_coordinator"] = "user",
    user_report: str | None = None,
) -> dict:
    """User reports (legacy default) or an explicitly identified coordinator retry. Actor/report are audit
    assertions, not authentication: only actual user messages justify actor=user. Coordinators must pass
    actor=delegated_coordinator and can only reset a clearly unsubmitted job to pending, never claim a
    submission or abandon a held job. Neither path is a label or intent signal. Do not include private facts
    in user_report; its text is not persisted, only its presence. Legacy user reports retain via=user."""
    if actor not in ("user", "delegated_coordinator"):
        raise InvariantError("Unknown application status actor")
    with box.store.exclusive():
        same = same_posting(box, box.store.applications())
        others = [j for j in dict.fromkeys(j for job_id in job_ids for j in same.get(job_id, [])) if j not in job_ids]
        busy = set([*job_ids, *others]) & (box.store.resume_jobs() | set(resuming_jobs(box)))
        if busy:
            raise InvariantError(f"Jobs {sorted(busy)} are being resumed now; wait for apply_status")
        if actor == "delegated_coordinator":
            if status != "pending":
                raise InvariantError("Coordinator cannot report user submission or abandonment")
            applications = box.store.applications()
            for job_id in [*job_ids, *others]:
                item = applications.get(job_id, {})
                if item.get("status") in ("held", "applied") or any(
                    code in (item.get("note") or "") for code in ("maybe_submitted", "interrupted")
                ):
                    raise InvariantError(
                        "Unresolved submission or held job: inspect evidence and use resume, not retry"
                    )
        record_marks(box.store, job_ids, others, status, actor, user_report)
    return {"job_ids": job_ids, "same_posting": others, "status": status}


def record_marks(store: Store, job_ids, others, status: str, actor: str, user_report: str | None) -> None:
    """The writes of a status change the user (or a coordinator retry) asked for, its listings of the same
    posting with it, and its decision row."""
    store.set_application_status(job_ids, status, by_user=actor == "user")
    store.list_applications(others, _day(None))
    store.set_application_status(others, status)
    store.record_decision(
        None,
        "application_status",
        {
            "job_ids": job_ids,
            "status": status,
            "approved_via": actor,
            "user_report_provided": bool(user_report and user_report.strip()),
        },
    )
