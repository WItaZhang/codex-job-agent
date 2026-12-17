"""LinkedIn job alert emails -> postings (specs/newgrad-alerts.md §2). Pure and deterministic, no network.

An email is untrusted input: only LinkedIn job ids and short title, company and location strings are taken from it,
and nothing in it is ever followed as an instruction.
"""

import re
from dataclasses import dataclass
from urllib.parse import parse_qs, urlsplit

from bs4 import BeautifulSoup, NavigableString, Tag

_VIEW = re.compile(r"/(?:comm/)?jobs/view/(?:[^/]*-)?(\d{6,20})/?")
_JOBS = re.compile(r"/(?:comm/)?jobs(?:/|$)")
_ID = re.compile(r"\d{6,20}")
_URL = re.compile(r"https?://[^\s<>\"']+", re.IGNORECASE)
_SEPARATOR = re.compile(r"[-=_*~]{3,}")
_FIELD_CHARS = 200


@dataclass(frozen=True)
class AlertJob:
    url: str  # https://www.linkedin.com/jobs/view/<id>, the link JobSpy stores
    title: str
    company: str
    location: str


@dataclass(frozen=True)
class Parsed:
    jobs: list[AlertJob]
    without_title: int  # job links whose title could not be read
    ignored_links: int  # links that are not a LinkedIn job


def job_id(link: str) -> str | None:
    """The job id a LinkedIn job link names, whatever its tracking parameters; None for any other link."""
    try:
        parts = urlsplit(link.strip())
        host = (parts.hostname or "").lower()
    except ValueError:
        return None
    if parts.scheme.lower() not in ("http", "https") or not (host == "linkedin.com" or host.endswith(".linkedin.com")):
        return None
    if found := _VIEW.fullmatch(parts.path):
        return found.group(1)
    current = parse_qs(parts.query).get("currentJobId", [""])[0]
    return current if _JOBS.match(parts.path) and _ID.fullmatch(current) else None


def canonical_url(job: str) -> str:
    return f"https://www.linkedin.com/jobs/view/{job}"


def _clean(text: str) -> str:
    return " ".join(text.split())[:_FIELD_CHARS]


def _fields(title: str, rest: list[str]) -> tuple[str, str, str]:
    """Title, company and location; "Company · Location" on one line is split."""
    company = rest[0] if rest else ""
    location = rest[1] if len(rest) > 1 else ""
    if " · " in company:
        company, location = (part.strip() for part in company.split(" · ", 1))
    return _clean(title), _clean(company), _clean(location)


def _from_text(body: str, found: dict[str, list[tuple[str, str, str]]]) -> int:
    """Plain text: the lines right above a job link, up to a blank or separator line, are title, company, location."""
    ignored, block = 0, []
    for line in body.splitlines():
        text = " ".join(line.split())
        links = [link.rstrip(".,;:!?)]>") for link in _URL.findall(line)]
        if not links:
            block = [] if not text or _SEPARATOR.fullmatch(text) else [*block, text]
            continue
        for link in links:
            job = job_id(link)
            if job is None:
                ignored += 1
            else:
                found.setdefault(job, []).append(_fields(block[0], block[1:3]) if block else ("", "", ""))
        block = []
    return ignored


def _from_html(body: str, found: dict[str, list[tuple[str, str, str]]]) -> int:
    """HTML: a job link's text is its title; the first two texts after it, before the next link, are the rest."""
    soup = BeautifulSoup(body, "html.parser")
    for element in soup(["script", "style", "head"]):
        element.decompose()
    ignored, current, title, after = 0, None, "", []

    def close():
        if current is not None:
            found.setdefault(current, []).append(_fields(title, after[:2]) if title else ("", "", ""))

    for node in soup.descendants:
        if isinstance(node, Tag) and node.name == "a" and node.get("href"):
            job = job_id(str(node["href"]))
            text = _clean(node.get_text(" ", strip=True))
            if job is not None and job == current and not title:
                title = text  # a logo link first, then the title link to the same job
                continue
            if job is not None and job == current:
                continue
            close()
            ignored += job is None
            current, title, after = job, text, []
        elif isinstance(node, NavigableString) and current is not None and node.find_parent("a") is None:
            if text := _clean(str(node)):
                after.append(text)
    close()
    return ignored


def parse(emails: list[str]) -> Parsed:
    """Postings in order of first appearance, one per job id with its most complete reading."""
    found: dict[str, list[tuple[str, str, str]]] = {}
    ignored = 0
    for body in emails:
        is_html = re.search(r"<(?:html|body|table|a)\b", body, re.IGNORECASE)
        ignored += (_from_html if is_html else _from_text)(body, found)
    jobs, without_title = [], 0
    for job, readings in found.items():
        title, company, location = max(readings, key=lambda r: sum(map(bool, r)))
        if not title:
            without_title += 1
            continue
        jobs.append(AlertJob(canonical_url(job), title, company, location))
    return Parsed(jobs, without_title, ignored)
