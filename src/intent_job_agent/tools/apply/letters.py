"""Record the chosen resume, with an optional validated letter, bound to its material version."""

import json
import subprocess
from pathlib import Path

from ... import (
    apply_bridge,
    materials,
)
from ...applications import applicant as applicant_files
from ...applications.cover_letter_check import BANNED_WORDS, check_letter
from ...domain import InvariantError
from ...resources import letter_skill
from ..context import ToolContext

DEFAULT_LETTER_SKILL = letter_skill()


def _chunks(text: str, size: int) -> list[str]:
    """Split text into parts of at most `size` characters, cutting after a line end when the part has one."""
    parts = []
    while len(text) > size:
        cut = text.rfind("\n", 0, size) + 1 or size
        parts.append(text[:cut])
        text = text[cut:]
    return [*parts, text] if text or not parts else parts


def get_cover_letter_materials(box: ToolContext, job_id: str | None = None) -> dict:
    """What a cover-letter writer needs: the skill to follow (the user's own when configured) and its context
    files, the resumes to choose from with the rules for choosing, and the checks save_cover_letter runs.
    Files are listed by id with their number of parts; read each one in full with get_cover_letter_file.
    A tailored resume adopted for a job is listed with its job_id: a letter for that
    job must use it. With job_id, only that job's tailored resume is listed."""
    applicant = box.files.ready_applicant(writing=True)
    skill = applicant.cover_letter_skill or DEFAULT_LETTER_SKILL
    rules = box.settings.apply.cover_letter
    files = _letter_material_files(box, applicant)

    def listed(file_id: str, path: str) -> dict:
        parts = _chunks(materials.text(applicant, files[file_id]), rules.read_chars)
        return {"id": file_id, "path": path, "parts": len(parts)}

    return {
        **(
            {
                "material_source": applicant.source.report(verify=False),
                "evidence": [{"id": i, "status": "reference only"} for i in applicant.source.notes],
            }
            if isinstance(applicant, materials.MaterialApplicant)
            else {}
        ),
        "skill": {
            "source": str(skill),
            "files": [listed(i, i.removeprefix("skill/")) for i in files if i.startswith("skill/")],
        },
        "context": [listed(i, str(files[i])) for i in files if i.startswith("context/")],
        "resumes": [
            {"id": r.id, "use_for": r.use_for}
            if r.job_id is None
            else {"id": r.id, "use_for": r.use_for, "job_id": r.job_id, "tailored": True}
            for r in applicant.resumes
            if r.job_id is None or job_id is None or r.job_id == job_id
        ],
        "resume_selection": listed("resume_selection", str(files["resume_selection"]))
        if "resume_selection" in files
        else None,
        "checks": {
            "words": [rules.min_words, rules.max_words],
            "max_attempts": rules.max_attempts,
            "banned_words": BANNED_WORDS,
            "other": "Start with 'Dear'; no em dash; no model self-talk; every number must appear in the "
            "chosen resume or the posting.",
        },
    }


def _letter_material_files(box: ToolContext, applicant: applicant_files.Applicant) -> dict[str, Path]:
    """Every file a cover-letter writer may read, by id. Nothing outside this list can be read."""
    skill = applicant.cover_letter_skill or DEFAULT_LETTER_SKILL
    files = {f"skill/{path.relative_to(skill)}": path for path in sorted(skill.rglob("*.md"))}
    if box.settings.execution_mode == "local_only" and applicant.cover_letter_skill:
        from intent_job_agent.workspace import _inside

        for path in files.values():
            _inside(box.data_dir, str(path))
    files |= {f"context/{n}": path for n, path in enumerate(applicant.cover_letter_context, 1)}
    if applicant.resume_selection:
        files["resume_selection"] = applicant.resume_selection
    if isinstance(applicant, materials.MaterialApplicant):
        files.update(applicant.source.notes)
    return files


def get_cover_letter_file(box: ToolContext, file_id: str, part: int = 1) -> dict:
    """One part of a file listed by get_cover_letter_materials. A long file comes in several parts (at most
    the configured number of characters each, cut at line ends): read parts 1 to `parts`."""
    applicant = box.files.ready_applicant(writing=True)
    files = _letter_material_files(box, applicant)
    if file_id not in files:
        raise InvariantError(f"{file_id!r} is not listed by get_cover_letter_materials")
    parts = _chunks(materials.text(applicant, files[file_id]), box.settings.apply.cover_letter.read_chars)
    if not 1 <= part <= len(parts):
        raise InvariantError(f"{file_id} has parts 1 to {len(parts)}, not {part}")
    return {"id": file_id, "part": part, "parts": len(parts), "text": parts[part - 1]}


def get_resume(box: ToolContext, resume_id: str) -> dict:
    """One resume's text (the source of every fact and number in a cover letter)."""
    applicant = box.files.ready_applicant(writing=True)
    resume = applicant.resume(resume_id)
    if isinstance(applicant, materials.MaterialApplicant) and resume.job_id is not None:
        resume = applicant.resume_for(resume.job_id, resume_id)
    response = {"id": resume.id, "use_for": resume.use_for, "text": resume.body()}
    if isinstance(applicant, materials.MaterialApplicant):
        response["material_version"] = applicant.version(resume)
    return response


def _letter_problems(box: ToolContext, job_id: str, resume_id: str, text: str, applicant=None) -> list[str]:
    applicant = applicant or box.files.ready_applicant(writing=True)
    resume = applicant.resume_for(job_id, resume_id)
    tailored = applicant.tailored_for(job_id)
    own = (
        [
            f"Job {job_id} has an adopted tailored resume {tailored.id}: write the letter from it, or withdraw "
            "the adoption (adopt_tailored_resume with only the job id) to use another resume"
        ]
        if tailored is not None and tailored.id != resume.id
        else []
    )
    rules = box.settings.apply.cover_letter
    job = box.store.job(job_id)
    return own + check_letter(text, resume.body(), job.description, rules.min_words, rules.max_words)


def check_cover_letter(box: ToolContext, job_id: str, resume_id: str, text: str) -> dict:
    """Run the cover-letter checks without saving."""
    return {"problems": _letter_problems(box, job_id, resume_id, text)}


def save_cover_letter(
    box: ToolContext, job_id: str, resume_id: str, text: str | None = None, material_version: str | None = None
) -> dict:
    """Check a letter and, only if it passes, save it with the resume it was written from and print a
    one-page PDF. Pass material_version exactly when get_resume returned it.
    Without text (the default): record only the resume this job is applied with and send no
    letter. The runner leaves an optional letter field empty; a form that requires one stops that job with
    cover_letter_required, and only then is a letter written and saved here (it replaces the choice)."""
    applicant = box.files.ready_applicant(writing=True)
    active = isinstance(applicant, materials.MaterialApplicant)
    resume = applicant.resume_for(job_id, resume_id)
    expected = applicant.version(resume) if active else None
    if expected != material_version:
        raise InvariantError("Material version missing or changed. Read the current resume and rewrite the letter.")
    txt, pdf = box.files.letter_files(job_id, active=active)
    none = box.files.no_letter_file(txt)
    if text is None:
        none.parent.mkdir(parents=True, exist_ok=True)
        none.write_text(json.dumps({"resume_id": resume.id, "version": expected}), encoding="utf-8")
        return {"ok": True, "problems": [], "letter": False, "resume_id": resume.id}
    problems = _letter_problems(box, job_id, resume_id, text, applicant)
    if problems:
        return {"ok": False, "problems": problems}
    name = json.loads(applicant.profile.read_text(encoding="utf-8"))["personal"]["full_name"]
    txt.parent.mkdir(parents=True, exist_ok=True)
    txt.write_text(text.strip() + "\n", encoding="utf-8")
    renderer = box.letter_renderer or apply_bridge.render_letter_pdf
    try:
        renderer(text, pdf, name, apply_bridge.letter_date())
    except (InvariantError, OSError, subprocess.SubprocessError) as error:
        txt.unlink(missing_ok=True)
        raise InvariantError(f"Could not print the letter: {error}") from error
    if active:
        materials.record_letter(txt, pdf, resume_id, material_version)
    else:
        box.store.save_cover_letter(job_id, resume_id)
    none.unlink(missing_ok=True)  # a letter written now is sent
    return {"ok": True, "problems": [], "txt": str(txt), "pdf": str(pdf)}
