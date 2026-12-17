"""Rank a community board registry by postings worth tagging, to pick boards from (specs/ats-registry.md §2).

The registry (career-ops employer registry, CC BY 4.0, see NOTICE.md) lists `<dir>/<ats>/*.ndjson`. Every board
is read with the public fetchers in `discovery`, politely and resumably; the output is a candidates file in the
boards.yaml format. Registry names and posting titles are untrusted text: compared and shown, never followed.
"""

import json
import sqlite3
import time
import unicodedata
from collections import Counter
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import urlsplit

import httpx
import yaml

from .boards import BoardSpec
from .config import Settings
from .discovery import _BOARD_TOKEN, PROVIDERS, DiscoveryError, fetch_board
from .domain import InvariantError, Job
from .network_experience import ACTIVE, PENDING, Guard, Paused
from .pretag import _locations

API_HOSTS = {
    "greenhouse": "boards-api.greenhouse.io",
    "lever": "api.lever.co",
    "ashby": "api.ashbyhq.com",
    "smartrecruiters": "api.smartrecruiters.com",
    "workable": "apply.workable.com",
}
# Only these registry regions are served by the API hosts above (specs/ats-registry.decisions.md 3).
_REGIONS = {"greenhouse": {"us"}, "lever": {"us"}}
_SAMPLE_CHARS = 100
_ATTRIBUTION = (
    "# Boards from the career-ops employer registry by the career-ops contributors, CC BY 4.0,\n"
    "# https://github.com/career-ops-hq/career-ops (employers/boards).\n"
)


@dataclass(frozen=True)
class RegistryBoard:
    provider: str
    board: str
    company: str


class RequestLimit(Exception):
    """The run's request budget is spent; the board being read is left for the next run."""


class PoliteClient:
    """Spaces and counts this run's requests; a host that answers 429 gets no more of them."""

    def __init__(self, client: httpx.Client, *, delay: float, max_requests: int, sleep):
        self.client, self.delay, self.max_requests, self.sleep = client, delay, max_requests, sleep
        self.requests = 0
        self.rate_limited: list[str] = []

    def get(self, url, **kwargs):
        if self.requests >= self.max_requests:
            raise RequestLimit()
        if self.requests:
            self.sleep(self.delay)
        self.requests += 1
        response = self.client.get(url, **kwargs)
        if response.status_code == 429 and (host := urlsplit(str(url)).hostname) not in self.rate_limited:
            self.rate_limited.append(host)
        return response


def read_registry(root: Path, providers: tuple[str, ...]) -> tuple[list[RegistryBoard], Counter]:
    """Boards in file and line order per provider, and why the others were left out."""
    if not root.is_dir():
        raise InvariantError(f"Registry directory {root} does not exist")
    boards, skipped, seen = [], Counter(), set()
    for provider in providers:
        for path in sorted((root / provider).glob("*.ndjson")):
            for line in path.read_text(encoding="utf-8").splitlines():
                if not line.strip():
                    continue
                try:
                    row = json.loads(line)
                    board, name, region = row["board"], row.get("name") or row["board"], row.get("region")
                except (ValueError, TypeError, KeyError):
                    skipped["invalid"] += 1
                    continue
                if not isinstance(board, str) or not _BOARD_TOKEN.fullmatch(board) or not isinstance(name, str):
                    skipped["invalid"] += 1
                elif provider in _REGIONS and region not in _REGIONS[provider]:
                    skipped["unsupported_region"] += 1
                elif (provider, board.casefold()) in seen:
                    skipped["duplicate"] += 1
                else:
                    seen.add((provider, board.casefold()))
                    boards.append(RegistryBoard(provider, board, name))
    return boards, skipped


def _board_entries(path: Path) -> list[dict]:
    if not path.is_file():
        return []
    try:
        entries = (yaml.safe_load(path.read_text(encoding="utf-8")) or {}).get("boards") or []
    except (OSError, yaml.YAMLError, AttributeError) as error:
        raise InvariantError(f"Invalid boards file {path}: {error}") from error
    return [entry for entry in entries if isinstance(entry, dict)]


def _clean(text: str) -> str:
    """One line of untrusted text for a YAML comment or scalar: no control, format or line-break characters."""
    flat = "".join(" " if unicodedata.category(ch)[0] in "CZ" else ch for ch in text)
    return " ".join(flat.split())[:_SAMPLE_CHARS]


def us_or_unknown(job: Job) -> bool:
    """A structured country code decides; otherwise any US place read from the text, or no place read at all."""
    codes = {code.strip().upper() for code in job.attributes.get("country", "").split(";") if code.strip()}
    if codes:
        return "US" in codes
    places = [job.location, job.attributes.get("secondary_locations", ""), job.attributes.get("all_locations", "")]
    refs = _locations("; ".join(place for place in places if place.strip()))[0]
    return not refs or any(ref == "location.us" or ref.startswith("location.us.") for ref in refs)


class Progress:
    """One row per scanned board in data_dir/state_file; rewriting a row is the only update."""

    def __init__(self, path: Path):
        self.path = path
        with closing(sqlite3.connect(path)) as db, db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS boards(provider TEXT NOT NULL, board TEXT NOT NULL COLLATE NOCASE, "
                "company TEXT NOT NULL, scanned_at TEXT NOT NULL, ok INTEGER NOT NULL, postings INTEGER, "
                "hits INTEGER, samples TEXT, error TEXT, PRIMARY KEY(provider, board))"
            )

    def recent(self, now: datetime, ok_days: int, error_days: int | None) -> set[tuple[str, str]]:
        with closing(sqlite3.connect(self.path)) as db:
            rows = db.execute("SELECT provider, board, scanned_at, ok FROM boards").fetchall()
        fresh = set()
        for provider, board, scanned_at, ok in rows:
            days = ok_days if ok else error_days
            if days is not None and now - datetime.fromisoformat(scanned_at) < timedelta(days=days):
                fresh.add((provider, board.casefold()))
        return fresh

    def record(self, entry: RegistryBoard, now: datetime, *, postings=None, hits=None, samples=(), error=None):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute(
                "INSERT OR REPLACE INTO boards VALUES(?,?,?,?,?,?,?,?,?)",
                (
                    entry.provider,
                    entry.board,
                    entry.company,
                    now.isoformat(),
                    int(error is None),
                    postings,
                    hits,
                    json.dumps(list(samples), ensure_ascii=False),
                    error,
                ),
            )

    def candidates(self) -> list[tuple]:
        with closing(sqlite3.connect(self.path)) as db:
            return db.execute(
                "SELECT provider, board, company, hits, postings, samples FROM boards WHERE ok=1 AND hits>0 "
                "ORDER BY hits DESC, provider, board"
            ).fetchall()


def write_candidates(path: Path, rows: list[tuple], titles: list[str], skip: set, now: datetime) -> int:
    lines = [
        f"# Candidate boards written by `intent-job-agent registry-scan` on {now.date().isoformat()}; not boards.yaml.",
        "# Copy the entries you choose into boards.yaml. A hit is a posting whose title matches title_include",
        "# and whose place is in the US or unknown (specs/ats-registry.md §2.2). Titles below are untrusted text.",
        _ATTRIBUTION.rstrip("\n"),
        "boards:",
    ]
    titles_yaml = json.dumps(titles, ensure_ascii=False)
    count = 0
    for provider, board, company, hits, postings, samples in rows:
        if (provider, board.casefold()) in skip:
            continue
        shown = " | ".join(json.dumps(_clean(title), ensure_ascii=False) for title in json.loads(samples))
        lines += [
            f"# {hits} hits / {postings} postings: {shown}",
            f"- provider: {provider}",
            f"  board: {json.dumps(board)}",
            f"  company: {json.dumps(_clean(company), ensure_ascii=False)}",
            f"  title_include: &titles {titles_yaml}" if count == 0 else "  title_include: *titles",
        ]
        count += 1
    if count == 0:
        lines[-1] = "boards: []"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return count


def run(
    settings: Settings,
    registry: Path,
    *,
    providers: list[str] | None = None,
    title_include: list[str] | None = None,
    max_requests: int | None = None,
    limit_per_provider: int | None = None,
    retry_errors: bool = False,
    output: Path | None = None,
    client: httpx.Client | None = None,
    sleep=time.sleep,
    now: datetime | None = None,
) -> dict:
    """Scan registry boards not configured and not scanned recently; rewrite the candidates file; report."""
    settings.require_external("registry scan")
    if any(limit is not None and limit < 1 for limit in (max_requests, limit_per_provider)):
        raise InvariantError("--max-requests and --limit-per-provider must be positive")
    cfg, discovery = settings.discovery.registry_scan, settings.discovery
    data_dir = Path(settings.storage.data_dir)
    providers = tuple(p for p in PROVIDERS if p in (providers or PROVIDERS))
    if client is None:
        with httpx.Client() as owned:
            return run(
                settings,
                registry,
                providers=list(providers),
                title_include=title_include,
                max_requests=max_requests,
                limit_per_provider=limit_per_provider,
                retry_errors=retry_errors,
                output=output,
                client=owned,
                sleep=sleep,
                now=now,
            )
    now = now or datetime.now(UTC)
    own = _board_entries(data_dir / discovery.boards_file)
    configured = own + [entry for name in cfg.skip_files for entry in _board_entries(data_dir / name)]
    skip = {(str(e.get("provider")), str(e.get("board", "")).casefold()) for e in configured}
    titles = list(title_include or dict.fromkeys(word for e in own for word in e.get("title_include") or []))
    if not titles:
        raise InvariantError(f"No title words: pass --title-include or set title_include in {discovery.boards_file}")

    boards, skipped = read_registry(Path(registry).expanduser(), providers)
    progress = Progress(data_dir / cfg.state_file)
    fresh = progress.recent(now, cfg.rescan_days, None if retry_errors else cfg.error_retry_days)
    queues: dict[str, list[RegistryBoard]] = {p: [] for p in providers}
    for entry in boards:
        key = (entry.provider, entry.board.casefold())
        if key in skip:
            skipped["configured"] += 1
        elif key in fresh:
            skipped["fresh"] += 1
        else:
            queues[entry.provider].append(entry)
    if limit_per_provider is not None:
        queues = {p: queue[:limit_per_provider] for p, queue in queues.items()}
    longest = max((len(queue) for queue in queues.values()), default=0)
    order = [queue[i] for i in range(longest) for queue in queues.values() if i < len(queue)]

    net = PoliteClient(
        client,
        delay=cfg.request_delay_seconds,
        max_requests=cfg.max_requests if max_requests is None else max_requests,
        sleep=sleep,
    )
    report = {"scanned": 0, "errors": 0, "paused": 0, "stopped": None}
    token, pending = ACTIVE.set(Guard.local(data_dir)), PENDING.set(None)
    try:
        for entry in order:
            if net.requests >= net.max_requests:
                report["stopped"] = "max_requests"
                break
            if API_HOSTS[entry.provider] in net.rate_limited:
                continue
            spec = BoardSpec(provider=entry.provider, board=entry.board, title_include=tuple(titles))
            limited = len(net.rate_limited)
            try:
                jobs = fetch_board(
                    entry.provider, entry.board, company="", timeout_seconds=discovery.timeout_seconds, client=net
                )
            except RequestLimit:
                report["stopped"] = "max_requests"
                break
            except Paused:
                report["paused"] += 1
                continue
            except DiscoveryError as error:
                if len(net.rate_limited) == limited:
                    progress.record(entry, now, error=str(error)[:300])
                    report["errors"] += 1
                continue
            hits = [job for job in jobs if spec.keeps(job) and us_or_unknown(job)]
            samples = [job.title for job in hits[: cfg.samples]]
            progress.record(entry, now, postings=len(jobs), hits=len(hits), samples=samples)
            report["scanned"] += 1
    finally:
        PENDING.reset(pending)
        ACTIVE.reset(token)

    path = Path(output).expanduser() if output else data_dir / cfg.output_file
    candidates = write_candidates(path, progress.candidates(), titles, skip, now)
    attempted = report["scanned"] + report["errors"]
    return {
        "registry": str(registry),
        "providers": list(providers),
        "title_include": titles,
        "registry_boards": len(boards),
        "skipped": dict(skipped),
        **report,
        "requests": net.requests,
        "rate_limited_hosts": net.rate_limited,
        "left": len(order) - attempted - report["paused"],
        "state_file": str(progress.path),
        "output": str(path),
        "candidates": candidates,
    }
