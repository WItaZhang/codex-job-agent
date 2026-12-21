"""Build runner inputs from the chosen materials and revalidate their source."""

from pathlib import Path

import yaml

from ... import apply_bridge, materials
from ...applications import apply_coordination, apply_fill, neon_channel
from ...domain import InvariantError
from ..context import ToolContext
from . import applicants


def check_batch_source(box: ToolContext, data: dict) -> None:
    config = materials.choice(box.data_dir / box.settings.apply.applicant_dir)
    current = config.mode if config else "default"
    if current != data.get("material_mode", "default"):
        raise InvariantError("material_mode: source selection changed, prepare a new batch")
    if current == "qianqian":
        apply_coordination.require_live_handoff(applicants.neon_probe(box))


def check_resume_source(box: ToolContext, job_ids: list[str] | None) -> None:
    config = materials.choice(box.data_dir / box.settings.apply.applicant_dir)
    if config and config.mode == "qianqian":
        apply_coordination.require_live_handoff(applicants.neon_probe(box))
    for hold in box.store.holds():
        if job_ids is None or hold["job_id"] in job_ids:
            check_batch_source(box, box.store.apply_batch(hold["batch_id"]))


def application_spec(box: ToolContext, job_id: str, mode: str, names=()) -> apply_bridge.ApplySpec:
    if mode == "submit":
        applicants.guard_submit(box, job_id, names)
    applicant = box.files.ready_applicant()
    letter = box.files.choice(job_id, applicant)
    if letter is None:
        raise InvariantError(f"No cover letter for {job_id}")
    txt, pdf = box.files.letter_files(job_id, active=isinstance(applicant, materials.MaterialApplicant))
    no_letter = letter.get("letter") is False
    if no_letter:  # a path that is never written: nothing to upload or paste
        txt = pdf = box.files.no_letter_file(txt).with_suffix(".unsent")
    resume = applicant.resume_for(job_id, letter["resume_id"])
    job = box.store.job(job_id)
    return apply_bridge.ApplySpec(
        job_id=job.id,
        mode=mode,
        url=job.url,
        title=job.title,
        company=job.company,
        resume_pdf=resume.pdf,
        resume_text=resume.text,
        resume_body=resume.body() if isinstance(resume, materials.PublishedResume) else None,
        letter_txt=txt,
        letter_pdf=pdf,
        no_letter=no_letter,
        onsite_ok=tuple(applicant.onsite_ok),
        relocation=applicant.relocation,
        open_answers=neon_channel.for_job(box.data_dir, box.settings.open_answers, applicant, job_id, resume),
    )


def step_list(box: ToolContext, batch_id: str | None, phase: str, jobs: list[dict], stem: str | None = None) -> Path:
    """The step's jobs written as a form-fill list: every job of the step, so the
    form-fill module's checks cover the auto-submitted ones too. Only the reviewed and careful ones are filled
    by it."""
    entries = []
    for job in jobs:
        stored = box.store.job(job["job_id"])
        letter = box.files.choice(job["job_id"]) or {}
        txt, _ = box.files.letter_files(job["job_id"])
        entries.append(
            apply_fill.list_entry(
                job["job_id"],
                stored.url or "",
                job["company"] or stored.company or "",
                job["title"] or stored.title or "",
                letter.get("resume_id", ""),
                "none" if letter.get("letter") is False else txt.resolve(),
            )
        )
    folder = box.data_dir / box.settings.form_fill.dir / box.settings.form_fill.lists_dir
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{stem or f'{batch_id}-{phase}'}.yaml"
    head = f"# Written by /apply: {stem or batch_id}, step {phase}. "
    head += "The form-fill module fills review and careful jobs.\n"
    body = yaml.safe_dump({"jobs": entries}, allow_unicode=True, sort_keys=False)
    path.write_text(head + body, encoding="utf-8")
    return path
