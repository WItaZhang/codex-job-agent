"""Applicant metadata and the per-job resume and optional letter.

Reading a saved choice must be safe inside an existing write transaction.
Loading an applicant separately records the observed protection list.
"""

import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path

from .. import materials
from ..config import Settings
from ..domain import InvariantError
from ..store import Store
from . import applicant as applicant_files


@dataclass(frozen=True, slots=True)
class ApplicationFiles:
    settings: Settings
    store: Store
    data_dir: Path

    def load_applicant(self, *, with_materials: bool = True) -> applicant_files.Applicant:
        """Read metadata; retain observed protection as a local audit-only write."""
        if self.settings.execution_mode == "local_only":
            from intent_job_agent.workspace import _inside, validate_applicant

            _inside(self.data_dir, str(self.data_dir / self.settings.apply.applicant_dir / applicant_files.FILE))
        applicant = applicant_files.load(self.data_dir, self.settings.apply.applicant_dir)
        if with_materials:
            applicant = materials.bind(applicant, self.settings)
        if self.settings.execution_mode == "local_only":
            validate_applicant(self.data_dir, applicant)
        # Guards also run in background workers: do not share the tool connection's write transaction.
        observer = Store(self.store.path, self.settings)
        try:
            effective = observer.observe_careful_companies(applicant.careful_companies)
        finally:
            observer.db.close()
        return applicant.model_copy(update={"careful_companies": effective})

    def ready_applicant(self, *, writing: bool = False) -> applicant_files.Applicant:
        applicant = self.load_applicant()
        if writing and isinstance(applicant, materials.MaterialApplicant):
            return applicant  # writing requires only the designated material source
        if not writing:
            materials.require_confirmed(applicant)
        missing = applicant.missing_files()
        if missing:
            raise InvariantError(f"Applicant files are missing: {missing}")
        unsafe = applicant_files.read_dir_problems(applicant, self.data_dir)
        if unsafe:
            raise InvariantError(f"apply_agent_read folders that would expose private files: {unsafe}")
        return applicant

    @staticmethod
    def no_letter_file(txt: Path) -> Path:
        """The record of a job applied without a letter: only its resume (and material version)."""
        return txt.with_suffix(".none.json")

    def letter_files(self, job_id: str, *, active: bool | None = None) -> tuple[Path, Path]:
        stem = re.sub(r"[^A-Za-z0-9_.-]", "_", job_id)
        folder = self.data_dir / self.settings.apply.letters_dir
        if active is None:
            config = materials.choice(self.data_dir / self.settings.apply.applicant_dir)
            active = config is not None and config.mode == "qianqian"
        if active:
            folder /= "qianqian"
            stem = hashlib.sha256(job_id.encode()).hexdigest()
        return folder / f"{stem}.txt", folder / f"{stem}.pdf"

    def choice(self, job_id: str, applicant=None) -> dict | None:
        if applicant is None:
            config = materials.choice(self.data_dir / self.settings.apply.applicant_dir)
            active = config is not None and config.mode == "qianqian"
        else:
            active = isinstance(applicant, materials.MaterialApplicant)
        txt, pdf = self.letter_files(job_id, active=active)
        if self.no_letter_file(txt).is_file():
            return self._no_letter_choice(job_id, self.no_letter_file(txt), applicant, active)
        if not txt.is_file() or not pdf.is_file():
            return None
        if not active:
            return self.store.cover_letter(job_id)
        return materials.check_letter_record(applicant or self._resume_applicant(active), job_id, txt, pdf)

    def _resume_applicant(self, active: bool) -> applicant_files.Applicant:
        """The applicant's resumes (bound to the material source when active) for checking a letter record."""
        applicant = applicant_files.load(self.data_dir, self.settings.apply.applicant_dir)
        return materials.bind(applicant, self.settings) if active else applicant

    def _no_letter_choice(self, job_id: str, path: Path, applicant, active: bool) -> dict | None:
        """{"resume_id", "letter": False} while the chosen resume is still the one to use (in Qianqian mode the
        same material version, and the adopted tailored resume when there is one); None asks for the choice again."""
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
            applicant = applicant or self._resume_applicant(active)
            resume = applicant.resume_for(job_id, record["resume_id"])
            tailored = applicant.tailored_for(job_id)
            if tailored is not None and tailored.id != resume.id:
                return None
            if active:
                if applicant.version(resume) != record["version"]:
                    return None
                if isinstance(resume, materials.PublishedResume):
                    applicant.source.pair(resume.pdf.stem)
        except (InvariantError, KeyError, TypeError, ValueError, OSError):
            return None
        return {"resume_id": resume.id, "letter": False}

    def has_choice(self, job_id: str) -> bool:
        return self.choice(job_id) is not None

    def letter_state(self, job_id: str) -> str:
        saved = self.choice(job_id)
        return "missing" if saved is None else "none" if saved.get("letter") is False else "ready"
