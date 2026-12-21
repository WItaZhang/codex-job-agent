"""Load applicant data and recheck company protection against every known listing."""

import json
from typing import Literal

from ... import materials
from ...applications import applicant as applicant_files
from ...applications import apply_fill, neon_channel, open_answers
from ...domain import InvariantError
from ...form_fill import inputs as form_fill_inputs
from ...form_fill import runner as form_fill
from ...form_fill.redact import Redactor
from ...jobs import career_sites
from ...jobs.discovery import CONFIGURED_COMPANY
from ...jobs.discovery import PROVIDERS as ATS_PROVIDERS
from ...store import Store
from ..context import ToolContext


def release_careful_companies(box: ToolContext, companies: list[str], user_report: str, actor: Literal["user"]) -> dict:
    """Record only an actual user's explicit removal request, never a coordinator's autonomous choice.
    First remove the named entries from applicant.yaml under that same user request, then call this tool.
    user_report is the non-sensitive explicit request/reference, not invented evidence. Actor is an audit
    assertion, NOT human authentication. Old careful batches stay fill-only; prepare a new batch afterwards.
    A later observed readdition restores protection. No private profile is read or configuration written."""
    if actor != "user" or not user_report.strip() or not companies:
        raise InvariantError("Release requires an explicit user request and named companies")
    if any(applicant_files.unknown_company(name) for name in companies):
        raise InvariantError("Name actual retained company entries to release")
    applicant = applicant_files.load(box.data_dir, box.settings.apply.applicant_dir)
    requested = {applicant_files.company_key(name) for name in companies}
    current = {applicant_files.company_key(name) for name in applicant.careful_companies}
    writer = Store(box.store.path, box.settings)
    try:
        writer.observe_careful_companies(applicant.careful_companies)
        with writer.exclusive():
            retained = writer.protected_companies()
            if requested & current:
                raise InvariantError("Remove the requested entries from applicant.yaml first, on the user's command")
            if not requested <= {applicant_files.company_key(name) for name in retained}:
                raise InvariantError("Release must name retained list entries, not matching job names")
            released = [name for name in retained if applicant_files.company_key(name) in requested]
            decision_id = writer.record_decision(
                None,
                "careful_companies_release",
                {
                    "companies": released,
                    "actor": "user",
                    "user_report": user_report.strip(),
                    "evidence_authenticated": False,
                },
            )
            effective = writer.protected_companies()
    finally:
        writer.db.close()
    return {"released": released, "careful_companies": effective, "decision_id": decision_id}


def company_names(box: ToolContext, job_id: str, ids=()) -> list[str]:
    """Known listing names and existing tags, never inferred corporate aliases."""
    names = []
    for key in dict.fromkeys((job_id, *ids)):
        job = box.store.job(key)
        names.append(job.company)
        company_key = applicant_files.company_key(job.company)
        configured_company = (
            job.source in ATS_PROVIDERS
            and bool(job.company.strip())
            and job.attributes.get(CONFIGURED_COMPANY) == job.company
        )
        if job.source not in career_sites.PROVIDERS and (
            company_key == applicant_files.company_key(job.source)
            or (company_key == applicant_files.company_key(job.board or "") and not configured_company)
        ):
            names.append("")  # source/board placeholder is not an identified employer
        names.extend(
            tag.removeprefix("company.").replace("_", " ")
            for tag in box.store.effective_tags(key)
            if tag.startswith("company.")
        )
    return list(dict.fromkeys(names))


def protected_company(box: ToolContext, job_id: str, applicant=None, names=()) -> bool:
    applicant = applicant or box.files.load_applicant(with_materials=False)  # required list, never default to []
    return any(
        applicant_files.careful(name, applicant.careful_companies) for name in (*names, *company_names(box, job_id))
    )


def guard_submit(box: ToolContext, job_id: str, names=()) -> None:
    applicant = box.files.load_applicant()
    materials.require_confirmed(applicant)
    if protected_company(box, job_id, applicant=applicant, names=names):
        raise InvariantError("Company is protected: stop before submit, including email; prepare again")


def submission_block(box: ToolContext, job_id: str, names=()) -> bool:
    try:
        guard_submit(box, job_id, names)
    except (InvariantError, OSError):
        return True  # no site actions; do not echo malformed private configuration
    return False


def neon_probe(box: ToolContext) -> dict:
    config = materials.choice(box.data_dir / box.settings.apply.applicant_dir)
    root = config.root.expanduser() if config and config.mode == "qianqian" else None
    return neon_channel.probe(box.settings.open_answers, root)


def answer_sheet(box: ToolContext, applicant) -> dict:
    """answers.yaml resolved as for a run, with checklist.yaml and the open-answer bank
    checked too. Errors are masked: a contact value written into answers.yaml by
    mistake is never echoed."""
    try:
        fields = form_fill_inputs.profile_field_paths(applicant.profile)
        profile = json.loads(applicant.profile.read_text(encoding="utf-8"))
    except (InvariantError, ValueError) as error:
        raise InvariantError(f"profile.json: {type(error).__name__}") from None
    values = form_fill.applicant_values(applicant)
    folder = applicant.folder
    try:
        sheet = form_fill_inputs.load_answers(folder / box.settings.form_fill.answers_file, fields, set(values))
        form_fill_inputs.load_checklist(folder / box.settings.form_fill.checklist_file)
        if applicant.open_answers is not None:
            load_answers(box, applicant, Redactor.from_profile(profile))
        return form_fill.resolve(sheet, profile, values)
    except InvariantError as error:
        raise InvariantError(Redactor.from_profile(profile).mask(str(error))) from None


def load_answers(box: ToolContext, applicant, redactor: Redactor | None) -> open_answers.Bank:
    return open_answers.load(applicant.open_answers, redactor, box.settings.open_answers.max_chars)


def profile_conflicts(box: ToolContext, applicant, answers) -> list[str]:
    """profile.json (read by code only, never returned) against answers.yaml on the one-to-one facts."""
    profile = json.loads(applicant.profile.read_text(encoding="utf-8"))
    return apply_fill.profile_conflicts(profile, answers)
