"""Opt-in, local-only reads of published application materials.

No discovery of accounts or repositories. The sidecar lives beside applicant.yaml.
Only the explicit local CLI changes the switch. Inspection never loads applicant
credentials, an answer sheet, a database, a browser, or a model.
"""

import argparse
import hashlib
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, TypeAdapter, field_validator

from .applications.applicant import Applicant, Resume
from .config import Settings
from .domain import InvariantError
from .resume_tailor.config import TailorFile
from .resume_tailor.render import TOOL_SECONDS, Programs

FILE = "materials.yaml"
RULES = Path(".claude/resume-eval")
INDEX = RULES / "directions.json"
NUMBERS = RULES / "approved_numbers.txt"
FACTS = {
    "sponsorship": (
        "work_auth.sponsorship_future + work_auth.sponsorship_opt_named / work_authorization.future_sponsorship"
    ),
    "availability": "availability.begin_immediately / availability.start",
    "location": "contact.* / contact.location",
}
Key = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_-]*$")]
Note = Annotated[str, StringConstraints(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_-]*\.md$")]


def _error(reason: str) -> InvariantError:
    return InvariantError(f"Qianqian mode: {reason}. No fallback to previous materials.")


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Choice(_Strict):
    mode: Literal["default", "qianqian"]
    root: Path
    branch: str = Field(min_length=1, pattern=r"^[A-Za-z0-9][A-Za-z0-9._/-]*$")
    interview: list[Note] = []
    required_directions: list[Key] = ["general_mle"]
    pending_facts: list[Literal["sponsorship", "availability", "location"]]

    @field_validator("interview")
    @classmethod
    def safe_notes(cls, names):
        if len(set(names)) != len(names) or any(
            re.search(r"credential|password|secret|token|profile|cookie|contact|login|keychain|private", n, re.I)
            for n in names
        ):
            raise ValueError("Invalid note list")
        return names

    def pending(self):
        return [FACTS[key] for key in dict.fromkeys(self.pending_facts)]


class Direction(_Strict):
    label: str = Field(min_length=1, pattern=r"^[^\r\n]+$")
    role: Key
    sections: dict[str, Key] = {}


class MaterialTailor(TailorFile):
    """Only the adapter can supply individually allowed notes, never a user-specified generic file alias."""

    evidence_files: dict[str, Path]


def choice(folder: Path) -> Choice | None:
    path = folder / FILE
    try:
        if path.is_symlink():
            raise _error("unsafe switch file")
        if not path.exists():
            return None
        if not path.is_file() or path.stat().st_nlink != 1:
            raise _error("unsafe switch file")
        content = path.read_text(encoding="utf-8")
        node = yaml.compose(content, Loader=yaml.SafeLoader)
        if not isinstance(node, yaml.MappingNode) or len({k.value for k, _ in node.value}) != len(node.value):
            raise _error("invalid or duplicate settings")
        raw = yaml.safe_load(content)
        return Choice.model_validate(raw)
    except (OSError, ValueError, TypeError, yaml.YAMLError):
        raise _error("invalid materials.yaml") from None


def _git(root: Path, *args: str) -> str:
    """Worktree metadata only. No optional index writes, lazy fetch, hooks or source scripts."""
    try:
        command = ["git", "--no-optional-locks", "--no-lazy-fetch", "-C", str(root), *args]
        result = subprocess.run(
            command,
            env={"PATH": os.defpath + os.pathsep + os.environ.get("PATH", ""), "GIT_TERMINAL_PROMPT": "0"},
            capture_output=True,
            check=True,
            timeout=TOOL_SECONDS,
        )
        return result.stdout.decode().strip()
    except (OSError, UnicodeError, subprocess.SubprocessError):
        raise _error("cannot verify the local Git checkout") from None


@lru_cache(maxsize=128)
def _publication(root: Path, head: str, key: str) -> str:
    """Only immutable Git metadata is cached. Always recheck the working files before using them."""
    files = [f"final/{key}.pdf", f"final/{key}.tex"]
    lines = _git(root, "log", "-1", "--format=%H", "--name-only", "--no-renames", head, "--", *files).splitlines()
    if not lines or set(filter(None, lines[1:])) != set(files):
        raise _error(f"{key} PDF and TeX were not published as a pair")
    return lines[0]


def _file(root: Path, rel: Path, *, read: bool = True) -> bytes:
    """Only regular, unlinked files reached through directories that are not symlinks."""
    if rel.is_absolute() or ".." in rel.parts or not rel.parts:
        raise _error("invalid source path")
    try:
        current = root
        for part in rel.parts:
            current /= part
            info = current.lstat()
            if stat.S_ISLNK(info.st_mode):
                raise _error("source symlinks are not permitted")
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or not info.st_size:
            raise _error(f"invalid or empty source file {rel}")
        if not read:
            return b""
        with current.open("rb") as stream:
            if not os.path.samestat(info, os.fstat(stream.fileno())):
                raise _error("source changed while opening a file")
            return stream.read()
    except OSError:
        raise _error(f"missing or unreadable source file {rel}") from None


def _matches(body: bytes, oid: str) -> bool:
    header = f"blob {len(body)}\0".encode()
    digest = hashlib.new("sha256" if len(oid) == 64 else "sha1", usedforsecurity=False)
    digest.update(header)
    digest.update(body)
    return digest.hexdigest() == oid


def pdf_text(body: bytes, settings: Settings) -> str:
    """Extract from the exact bytes already verified. No derived document is written."""
    program = Programs(settings.resume_tailor).path("pdftotext")
    if not program:
        raise _error("pdftotext is unavailable")
    try:
        result = subprocess.run(
            [program, "-layout", "-", "-"],
            input=body,
            capture_output=True,
            check=True,
            timeout=TOOL_SECONDS,
            env={"PATH": os.defpath},
        )
        return result.stdout.decode("utf-8").strip()
    except (OSError, UnicodeError, subprocess.SubprocessError):
        raise _error("local PDF extraction failed") from None


@dataclass(frozen=True)
class Catalog:
    config: Choice
    root: Path
    head: str
    blobs: dict[Path, str]
    directions: dict[str, Direction]
    settings: Settings

    @property
    def notes(self):
        return {f"evidence/{name}": self.root / "interview" / name for name in self.config.interview}

    def verified(self, rel: Path) -> bytes:
        if rel not in self.blobs:
            raise _error(f"unpublished file {rel}")
        data = _file(self.root, rel)
        if not _matches(data, self.blobs[rel]):
            raise _error(f"unpublished change in {rel}")
        return data

    def pair(self, key: str) -> tuple[bytes, bytes]:
        _publication(self.root, self.head, key)
        pdf = self.verified(Path("final") / f"{key}.pdf")
        tex = self.verified(Path("final") / f"{key}.tex")
        if not pdf.startswith(b"%PDF-"):
            raise _error(f"invalid PDF for {key}")
        return pdf, tex

    def text(self, path: Path) -> str:
        rel = path.relative_to(self.root)
        if rel.parent == Path("final"):
            _, data = self.pair(rel.stem)
        else:
            data = _file(self.root, rel) if path in self.notes.values() else self.verified(rel)
        try:
            return data.decode("utf-8")
        except UnicodeError:
            raise _error(f"invalid text in {rel}") from None

    @property
    def approved(self):
        return NUMBERS in self.blobs and _matches(_file(self.root, NUMBERS), self.blobs[NUMBERS])

    @property
    def role_files(self) -> dict[str, Path]:
        roles = {d.role for d in self.directions.values()} | {
            role for d in self.directions.values() for role in d.sections.values()
        }
        return {role: self.root / RULES / "roles" / f"{role}.md" for role in sorted(roles)}

    @property
    def support(self) -> list[Path]:
        return [RULES / "style.md", RULES / "rubric.md", *(p.relative_to(self.root) for p in self.role_files.values())]

    def tailor(self) -> TailorFile:
        for rel in self.support:
            self.verified(rel)
        base = self.root / RULES
        return MaterialTailor(
            roles=self.role_files,
            role_sections={d.role: d.sections for d in self.directions.values() if d.sections},
            style=base / "style.md",
            rubric=base / "rubric.md",
            approved_numbers=self.root / NUMBERS if self.approved else None,
            evidence_files=self.notes,
        )

    def resumes(self) -> list["PublishedResume"]:
        resumes = []
        for name, direction in self.directions.items():
            pdf = self.root / "final" / f"{name}.pdf"
            resumes.append(
                PublishedResume(
                    id="recommendation_algorithm" if name == "rec_algorithm" else name,
                    use_for=direction.label,
                    pdf=pdf,
                    text=pdf,
                    tex=pdf.with_suffix(".tex"),
                    source=self,
                )
            )
        return resumes

    def report(self, *, verify: bool, inspect_pairs: bool = False) -> dict:
        resumes = self.resumes()
        versions = {}
        if verify or inspect_pairs:
            for rel in self.support:
                self.verified(rel)
            for resume in resumes:
                if verify:
                    resume.body()
                else:
                    self.pair(resume.pdf.stem)
                versions[resume.id] = _publication(self.root, self.head, resume.pdf.stem)
            if (
                _git(self.root, "rev-parse", "HEAD") != self.head
                or _git(self.root, "branch", "--show-current") != self.config.branch
            ):
                raise _error("source revision changed during verification")
        return {
            "mode": "qianqian",
            "available": True,
            "branch": self.config.branch,
            "revision": self.head,
            "publications": versions,
            "resumes": [r.id for r in resumes],
            "routes": {r.id: r.pdf.stem for r in resumes},
            "interview_files": len(self.notes),
            "warnings": [] if self.approved else ["Unpublished numbers excluded from approved evidence"],
            "pending_facts": self.config.pending(),
            "verified_pdf_text": verify,
        }


class PublishedResume(Resume):
    """The PDF doubles as the text source. Never interpret it as a UTF-8 companion file."""

    source: Catalog = Field(exclude=True, repr=False)

    def body(self) -> str:
        source = self.source
        data, _ = source.pair(self.pdf.stem)
        text = pdf_text(data, source.settings)
        if not text.strip():
            raise _error(f"empty PDF text for {self.id}")
        return text


class MaterialApplicant(Applicant):
    source: Catalog = Field(exclude=True, repr=False)

    def version(self, resume: Resume) -> str:
        if isinstance(resume, PublishedResume):
            files = [
                resume.pdf.relative_to(self.source.root),
                resume.tex.relative_to(self.source.root),
                INDEX,
                RULES / "style.md",
            ]
            signature = [self.source.blobs[rel] for rel in files]
        else:
            signature = [resume.sha256, hashlib.sha256(resume.text.read_bytes()).hexdigest()]
        identity = [str(self.source.root), self.source.config.branch, resume.id, *signature]
        return hashlib.sha256(json.dumps(identity).encode()).hexdigest()


def catalog(config: Choice, settings: Settings, folder: Path) -> Catalog:
    settings.require_external("Qianqian material source")
    try:
        root = config.root.expanduser()
        if not root.is_absolute() or root.resolve(strict=True) != root or not root.is_dir():
            raise _error("source directory is unavailable")
        local = folder.resolve().parent
        if (
            root in (Path(root.anchor), Path.home())
            or root.is_relative_to(local)
            or local.is_relative_to(root)
            or not (root / ".git").is_dir()
            or (root / ".git").is_symlink()
        ):
            raise _error("expected a separate main checkout")
        top, branch = _git(root, "rev-parse", "--show-toplevel", "--abbrev-ref", "HEAD").splitlines()
        if Path(top) != root or branch != config.branch or branch == "HEAD":
            raise _error("source checkout or branch does not match")
        head = _git(root, "rev-parse", "--verify", "HEAD")
        tree = _git(root, "ls-tree", "-r", head, "--", "final", RULES.as_posix())
        blobs = {}
        for entry in tree.splitlines():
            meta, rel = entry.split("\t", 1)
            mode, kind, oid = meta.split()
            if mode in ("100644", "100755") and kind == "blob":
                blobs[Path(rel)] = oid
        raw = _file(root, INDEX)
        if INDEX not in blobs or not _matches(raw, blobs[INDEX]):
            raise _error("unpublished or invalid direction index")
        directions = TypeAdapter(dict[Key, Direction]).validate_json(raw)
        if not directions or set(config.required_directions) - directions.keys():
            raise _error("required resume directions are missing")
        source = Catalog(config, root, head, blobs, directions, settings)
        if len({r.id for r in source.resumes()}) != len(directions):
            raise _error("direction aliases collide")
        for rel in source.support:
            if rel not in blobs:
                raise _error(f"not published: {rel}")
            _file(root, rel, read=False)
        for path in source.notes.values():
            _file(root, path.relative_to(root), read=False)
        for key in directions:
            for suffix in ("pdf", "tex"):
                rel = Path("final") / f"{key}.{suffix}"
                if rel not in blobs:
                    raise _error(f"incomplete published pair for {key}")
                _file(root, rel, read=False)
        return source
    except InvariantError:
        raise
    except (OSError, RuntimeError, ValueError, TypeError):
        raise _error("invalid or unavailable checkout or direction index") from None


def bind(applicant: Applicant, settings: Settings) -> Applicant:
    config = choice(applicant.folder)
    if not config or config.mode == "default":
        return applicant
    settings.require_external("Qianqian material source")
    source = catalog(config, settings, applicant.folder)
    resumes = [*source.resumes(), *(r for r in applicant.resumes if r.job_id is not None)]
    if len({r.id for r in resumes}) != len(resumes):
        raise _error("duplicate resume id")
    return MaterialApplicant.model_validate(
        {
            **applicant.model_dump(),
            "source": source,
            "resumes": resumes,
            "resume_selection": source.root / INDEX,
            "cover_letter_skill": None,
            "cover_letter_context": [source.root / RULES / "style.md"],
            "resume_tailor": source.root / INDEX,
            "apply_agent_read": [],
        }
    )


def require_clear(folder: Path) -> None:
    """Selecting different writing materials is never confirmation of an application fact."""
    config = choice(folder)
    if config and (pending := config.pending()):
        raise InvariantError("Qianqian mode: personal facts pending verification: " + "; ".join(pending))


def require_confirmed(applicant: Applicant) -> None:
    require_clear(applicant.folder)
    if isinstance(applicant, MaterialApplicant) and applicant.source.config != choice(applicant.folder):
        raise _error("source selection changed during preparation")


def text(applicant: Applicant, path: Path) -> str:
    if isinstance(applicant, MaterialApplicant) and path.is_relative_to(applicant.source.root):
        return applicant.source.text(path)
    return path.read_text(encoding="utf-8")


def _letter_digests(txt: Path, pdf: Path) -> list[str]:
    return [hashlib.sha256(p.read_bytes()).hexdigest() for p in (txt, pdf)]


def record_letter(txt: Path, pdf: Path, resume_id: str, version: str) -> None:
    """Private local receipt. The original job's letter files and database row stay untouched."""
    receipt = {"resume_id": resume_id, "version": version, "files": _letter_digests(txt, pdf)}
    txt.with_suffix(".json").write_text(json.dumps(receipt), encoding="utf-8")


def check_letter_record(applicant: Applicant, job_id: str, txt: Path, pdf: Path) -> dict | None:
    if not isinstance(applicant, MaterialApplicant):
        return None
    try:
        receipt = json.loads(txt.with_suffix(".json").read_text(encoding="utf-8"))
        resume = applicant.resume_for(job_id, receipt["resume_id"])
        tailored = applicant.tailored_for(job_id)
        if tailored and tailored.id != resume.id:
            return None
        if applicant.version(resume) != receipt["version"] or receipt["files"] != _letter_digests(txt, pdf):
            return None
    except (KeyError, TypeError, ValueError, OSError):
        return None
    if isinstance(resume, PublishedResume):
        applicant.source.pair(resume.pdf.stem)
    return {"resume_id": resume.id}


def status(folder: Path, settings: Settings) -> dict:
    config = choice(folder)
    if not config or config.mode == "default":
        return {"mode": "default", "enabled": False, "pending_facts": config.pending() if config else []}
    base = {"mode": "qianqian", "enabled": True, "pending_facts": config.pending()}
    try:
        return {**base, **catalog(config, settings, folder).report(verify=False, inspect_pairs=True)}
    except InvariantError as exc:
        return {**base, "available": False, "problem": str(exc)}


def switch(folder: Path, settings: Settings, action: str) -> dict:
    if action == "status":
        return status(folder, settings)
    config = choice(folder)
    if config is None or action not in ("on", "off", "check"):
        raise _error("configure materials.yaml before switching")
    settings.require_external("Qianqian mode switch")
    if folder.is_symlink() or folder.resolve() != folder.absolute():
        raise _error("invalid applicant folder")
    report = (
        {"pending_facts": config.pending()}
        if action == "off"
        else catalog(config, settings, folder).report(verify=True)
    )
    if action == "check":
        return {**report, "mode": config.mode, "enabled": config.mode == "qianqian"}
    mode = "qianqian" if action == "on" else "default"
    if config.mode != mode:
        updated = {**config.model_dump(mode="json"), "mode": mode}
        with tempfile.NamedTemporaryFile(mode="w", dir=folder, encoding="utf-8", delete=False) as tmp:
            tmp.write(yaml.safe_dump(updated, allow_unicode=True, sort_keys=False))
        try:
            if choice(folder) != config:
                raise _error("configuration changed during verification")
            os.replace(tmp.name, folder / FILE)
        finally:
            Path(tmp.name).unlink(missing_ok=True)
    return {**report, "enabled": mode == "qianqian", "mode": mode}


def main(argv=None):
    parser = argparse.ArgumentParser(description="Offline material status and source selection")
    parser.add_argument("action", choices=("status", "check", "on", "off"))
    parser.add_argument("--config", default="configs/default.yaml")
    args = parser.parse_args(argv)
    try:
        settings = Settings.load(args.config)
        folder = Path(settings.storage.data_dir).expanduser().absolute() / settings.apply.applicant_dir
        result = switch(folder, settings, args.action)
    except InvariantError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except (OSError, ValueError, yaml.YAMLError):
        print("Cannot read or update local material settings", file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return int(result.get("available") is False)


if __name__ == "__main__":
    sys.exit(main())
