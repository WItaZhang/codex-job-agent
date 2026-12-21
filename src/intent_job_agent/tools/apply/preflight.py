"""Preflight materials, host capabilities and verified open-question handoffs."""

import shutil

from ... import gmail_setup, materials
from ...applications import applicant as applicant_files
from ...applications import apply_coordination, neon_channel
from ...domain import InvariantError
from .. import shortlist
from ..context import ToolContext
from . import applicants
from .letters import DEFAULT_LETTER_SKILL


def _chrome_found() -> bool:
    from intent_job_agent.vendor.applypilot import config

    try:
        config.get_chrome_path()
    except FileNotFoundError:
        return False
    return True


def _coordination_setup(box: ToolContext, source: dict, selection_id: str | None, handoff: dict | None) -> dict:
    """A local, read-only preview. Do not call _applicant(), whose protection observer writes an audit."""
    neon = applicants.neon_probe(box) if source.get("enabled") else None
    result = apply_coordination.preflight(source, box.settings.open_answers, selection_id=selection_id, neon=neon)
    if selection_id is None:
        if handoff is not None:
            raise InvariantError("A handoff requires the exact selection_id")
        return result
    selection = box.store.apply_selection(selection_id)
    try:
        rows = shortlist.selected_rows(box, selection)
    except InvariantError:
        result["blockers"].append(apply_coordination.issue("selection_changed", "selection"))
        return result
    jobs = {row["job_id"]: selection["jobs"][row["job_id"]] for row in rows}
    result["pending"] = len(jobs)
    if not jobs:
        result["blockers"].append(apply_coordination.issue("selection_empty", "selection"))
    elif handoff is not None and source.get("available"):
        try:
            applicant = materials.bind(
                applicant_files.load(box.data_dir, box.settings.apply.applicant_dir), box.settings
            )
        except (InvariantError, OSError):
            raise InvariantError("source_unavailable: cannot verify the selected materials") from None
        if not isinstance(applicant, materials.MaterialApplicant) or applicant.source.head != source["revision"]:
            raise InvariantError("source_unavailable: source changed during the request")
        result["handoff"] = apply_coordination.local_handoff(
            handoff, selection_id, jobs, applicant, box.settings.open_answers
        )
    return result


def get_apply_setup(
    box: ToolContext,
    check_connections: bool = False,
    materials_only: bool = False,
    selection_id: str | None = None,
    handoff: dict | None = None,
) -> dict:
    """Whether applying is set up: the applicant files (never their contents), resumes, what is plugged in,
    and required programs. Default is offline. Within authorized business/check scope,
    check_connections verifies Gmail with an empty search, never authorization or mail contents.
    materials_only reports local source, versions, pending field names and coordination blockers. Never checks
    connections or opens the profile. With a selection_id, optionally check one local handoff containing
    job_id, resume_id, question, kind, max_chars, ai_allowed and optional reply={request_id, answer}.
    A local reply check is not verified delivery. It cannot enable execution or populate the answer bank."""
    if not materials_only and (selection_id is not None or handoff is not None):
        raise InvariantError("Use materials_only=true for local coordination")
    if materials_only:
        box.settings.require_external("External material sources")
    elif box.settings.execution_mode == "local_only":
        return _local_setup(box)

    source = materials.status(box.data_dir / box.settings.apply.applicant_dir, box.settings)
    if materials_only:
        if source["enabled"] or selection_id is not None or handoff is not None:
            source["skydive"] = _coordination_setup(box, source, selection_id, handoff)
        return source
    if source["pending_facts"] or source["enabled"]:
        return _material_setup(box, source)
    return _web_setup(box, check_connections)


def _local_setup(box: ToolContext) -> dict:
    """Check file existence without opening personal data or testing a connection."""
    try:
        applicant = box.files.load_applicant()
        missing = applicant.missing_files()
    except InvariantError as error:
        missing = [str(error)]
    return {
        "ready": False,
        "materials_ready": None,  # Answer/profile consistency is deliberately not inspected in this mode.
        "can_start_web": False,
        "gmail": gmail_setup.status(box.settings),
        "execution_mode": "local_only",
        "execution_disabled": True,
        "reason": "This local-only workspace disables applications",
        "missing": missing,
        "inspection": "local metadata and file existence only; programs and profile/env contents not inspected",
    }


def _material_setup(box: ToolContext, selection: dict) -> dict:
    """External writing materials never imply readiness to start a web application."""
    return {
        "skydive": _coordination_setup(box, selection, None, None),
        "ready": False,
        "can_start_web": False,
        "materials_ready": False,
        "writing_materials_ready": selection.get("available"),
        "resumes": [{"id": rid} for rid in selection.get("resumes", [])],
        "material_source": selection,
        "pending_facts": selection["pending_facts"],
        "missing": [selection["problem"]] if "problem" in selection else [],
        "profile_conflicts": None,
        "profile_checked": False,
        "gmail": {"ready": False, "status": "not_checked"},
        "missing_programs": [],
        "inspection": "material source only; application checks blocked",
    }


def _web_setup(box: ToolContext, check_connections: bool) -> dict:
    folder = applicant_files.folder(box.data_dir, box.settings.apply.applicant_dir)
    programs = {name: shutil.which(name) is not None for name in ("claude", "npx")}
    browser = box.settings.apply.browser_executable
    programs["chrome"] = shutil.which(browser) is not None if browser else _chrome_found()
    mail = gmail_setup.status(box.settings, connect=check_connections)
    prerequisites = {
        "programs": programs,
        "missing_programs": [name for name, found in programs.items() if not found],
        "gmail": mail,
        "ready_scope": "Applicant materials, program presence and enabled Gmail search only; "
        "not model login, browser session, website access or application success.",
        "warnings": [] if mail["ready"] else [mail["next_action"]],
    }
    try:
        applicant = box.files.load_applicant()
    except InvariantError as error:
        return {
            **prerequisites,
            "ready": False,
            "materials_ready": False,
            "can_start_web": False,
            "missing": [str(error)],
            "folder": str(folder),
        }
    missing = applicant.missing_files() + applicant_files.read_dir_problems(applicant, box.data_dir)
    sheet_problems, conflicts, bank = [], [], {}
    if not missing:
        try:
            conflicts = applicants.profile_conflicts(box, applicant, applicants.answer_sheet(box, applicant))
        except InvariantError as error:
            sheet_problems.append(str(error))
    if applicant.open_answers is not None:  # Report only the file and count.
        bank = {"open_answers": {"file": str(applicant.open_answers), "accepted": None}}
        if not missing and not sheet_problems:
            bank["open_answers"]["accepted"] = len(applicants.load_answers(box, applicant, None).accepted)
    materials_ready = not (missing or sheet_problems or conflicts)
    can_start_web = materials_ready and all(programs.values())
    return {
        **prerequisites,
        "materials_ready": materials_ready,
        "can_start_web": can_start_web,
        "ready": can_start_web and (mail["ready"] or not mail["enabled"]),
        "missing": missing,
        # answers.yaml, checklist.yaml or the open-answer bank
        "answer_sheet_problems": sheet_problems,
        **bank,
        "profile_conflicts": conflicts,  # field names only
        "folder": str(folder),
        "resumes": [{"id": r.id, "use_for": r.use_for} for r in applicant.resumes],
        "resume_selection": str(applicant.resume_selection) if applicant.resume_selection else None,
        "cover_letter_skill": str(applicant.cover_letter_skill or DEFAULT_LETTER_SKILL),
        "careful_companies": list(applicant.careful_companies),
        "apply_agent_read": [str(path) for path in applicant.apply_agent_read],
        "onsite_ok": list(applicant.onsite_ok),
        "relocation": applicant.relocation,
        "review_first": box.settings.apply.review_first,
    }


def ask_open_question(
    box: ToolContext, selection_id: str, handoff: dict, user_report: str | None = None, user_text: str | None = None
) -> dict:
    """Qianqian mode: send one open question of a job in the selection to the designated target, a new headless
    conversation on the harness and model open_answers.neon configures (agy on Gemini 4 Neon, or Claude Code),
    fed by the material source's own bundle, and keep the answer only when its receipt checks out against the
    harness's own run record (the model it used, a newly created conversation, the exact request).
    handoff as get_apply_setup's: job_id, resume_id (the one the job applies
    with), question (verbatim, from the runner's "NOTE: OPEN_QUESTION:" line or the page), kind, max_chars,
    ai_allowed; never a reply. ai_allowed=false is refused: the applicant answers personally. The job's next
    run pastes the verified answer verbatim; nothing is filled or sent to a site here. Asking the same question
    again reuses the verified answer. Takes minutes per question.
    status "needs_owner": the model listed what only the applicant can confirm; the answer and that list are
    returned to show them verbatim, and the answer is not used until the applicant replies. Then call again
    with user_report (where their actual message is) to confirm it as it is, plus user_text when they gave
    their own wording (used verbatim). Never confirm for them."""
    if "reply" in handoff:
        raise InvariantError("invalid_handoff: ask_open_question takes a question, never a reply")
    source = materials.status(box.data_dir / box.settings.apply.applicant_dir, box.settings)
    setup = _coordination_setup(box, source, selection_id, handoff)
    blocked = {b["code"] for b in setup["blockers"]} - {"facts_pending"}  # facts gate applying, not writing
    if blocked or "handoff" not in setup:
        raise InvariantError(f"{', '.join(sorted(blocked)) or 'source_unavailable'}: resolve before asking")
    request = setup["handoff"]["request"]
    applicant = materials.bind(applicant_files.load(box.data_dir, box.settings.apply.applicant_dir), box.settings)
    resume = applicant.resume_for(request["job_id"], request["resume_id"])
    if isinstance(resume, materials.PublishedResume):
        applicant.source.pair(resume.pdf.stem)  # its LaTeX source is the published one
    if resume.tex is None or not resume.tex.is_file():
        raise InvariantError("neon_resume_source: no LaTeX source for this resume")
    job = box.store.job(request["job_id"])
    folder = box.data_dir / box.settings.open_answers.neon.dir / job.id / request["request_id"][:16]
    if user_report is not None:
        result = neon_channel.confirm(folder, request, user_report, user_text)
    elif user_text is not None:
        raise InvariantError("invalid_confirmation: user_text needs the user_report of the applicant's message")
    else:
        result = neon_channel.ask(
            box.settings.open_answers,
            applicant.source.root,
            request,
            company=job.company,
            title=job.title,
            description=job.description,
            tex=resume.tex,
            folder=folder,
        )
    view = {
        "job_id": job.id,
        "request_id": request["request_id"],
        "status": "verified" if neon_channel.usable(result) else "needs_owner",
        "model": result["label"],
        "conversation_id": result["conversation_id"],
        "answer_chars": len(result["answer"]),
        "folder": str(folder),
    }
    if view["status"] == "needs_owner":
        view.update(answer=result["answer"], needs_owner=result["needs_owner"])
    return view
