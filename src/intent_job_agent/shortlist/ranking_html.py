"""The local, regenerable score ranking for pending postings."""

import json
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime
from html import escape
from pathlib import Path
from string import Template
from urllib.parse import urlsplit

from ..domain import Job
from ..store import Store
from .apply_list import Posting
from .exports import atomic_text


def _local_day(value: str) -> str:
    return datetime.fromisoformat(value).astimezone().date().isoformat()


def fetch_days(store: Store, stage: Path) -> dict[str, str]:
    days = {}
    for row in store.db.execute("SELECT job_ids, fetched_at FROM board_snapshots ORDER BY fetched_at"):
        for job_id in json.loads(row["job_ids"]):
            days.setdefault(job_id, _local_day(row["fetched_at"]))
    if stage.is_file():
        imported = {row["url"]: row["job_id"] for row in store.external_rows() if row["job_id"]}
        with closing(sqlite3.connect(stage.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            columns = {row[1] for row in db.execute("PRAGMA table_info(jobs)")}
            if {"url", "discovered_at"} <= columns:
                for url, stamp in db.execute("SELECT url, discovered_at FROM jobs WHERE discovered_at IS NOT NULL"):
                    try:
                        if job_id := imported.get(url):
                            day = _local_day(stamp)
                            days[job_id] = min(day, days.get(job_id, day))
                    except (ValueError, TypeError):
                        continue
    return days


@dataclass(frozen=True)
class Row:
    job: Job
    ids: list[str]
    score: float | str
    stamp: str
    location: str
    direction: str = ""
    level: str = ""
    reason: str = ""
    pending_jd: bool = False


_COLUMNS = {
    "rank": "排名",
    "score": "分数",
    "title": "岗位",
    "company": "公司",
    "location": "地点",
    "stamp": "首次抓取",
}
_STATUS = {"applied": "已申请", "dismissed": "已过期或放弃"}


def _title(item: Row) -> str:
    job = item.job
    title = escape(job.title)
    try:
        link = urlsplit(job.url)
        if link.scheme in {"http", "https"} and link.hostname:
            title = f'<a href="{escape(job.url)}" target="_blank" rel="noopener noreferrer">{title}</a>'
    except ValueError:
        pass  # Malformed links are still useful as plain titles.
    return title + (" <small>JD 待补</small>" if item.pending_jd else "")


def _row(rank: int, item: Row, columns: dict[str, str], day: str) -> str:
    cells = {
        "rank": str(rank),
        "score": escape(str(item.score)),
        "title": _title(item),
        "company": escape(item.job.company),
        "location": escape(item.location),
        "stamp": f"<time>{escape(item.stamp)}</time>",
        "direction": escape(item.direction),
        "level": escape(item.level),
        "reason": escape(item.reason),
    }
    fresh = ' class="fresh"' if item.stamp == day else ""
    values = "".join(f'<td class="{key}">{cells[key]}</td>' for key in columns)
    marks = "".join(
        f'<td class="{key}"><label><input type="checkbox" data-status="{key}" '
        f'aria-label="{label} {escape(item.job.title)}"><span>{label}</span></label></td>'
        for key, label in _STATUS.items()
    )
    return f'<tr data-ids="{escape(json.dumps(item.ids))}"{fresh}>{values}{marks}</tr>'


def write_page(
    path: Path,
    day: str,
    rows: list[Row],
    *,
    title: str,
    summary: str,
    columns: dict[str, str],
    storage_key: str,
    legacy_key: str,
) -> None:
    """Render once. Source text may contain HTML or even the template's own placeholders."""
    template = Template(Path(__file__).with_name("ranking.html").read_text(encoding="utf-8"))
    page = template.substitute(
        title=escape(title),
        day=escape(day),
        summary=escape(summary),
        layout="wide" if "reason" in columns else "standard",
        storage_key=escape(storage_key),
        legacy_key=escape(legacy_key),
        headings="".join(f'<th class="{key}" scope="col">{label}</th>' for key, label in (columns | _STATUS).items()),
        rows="\n".join(_row(rank, row, columns, day) for rank, row in enumerate(rows, 1)),
    )
    with atomic_text(path) as out:
        out.write(page)


def write(path: Path, day: str, pending: list[Posting], days: dict[str, str]) -> None:
    rows = [
        Row(
            job=posting.use.job,
            ids=[j.id for j in posting.listings],
            score=max(candidate.result.score for candidate in posting.candidates),
            stamp=min((days[j.id] for j in posting.listings if j.id in days), default="未知"),
            location=", ".join(dict.fromkeys(j.location for j in posting.offered if j.location)),
            pending_jd=posting.use.job.attributes.get("jd_status") == "pending",
        )
        for posting in pending
    ]
    rows.sort(key=lambda row: (row.stamp == day, row.score), reverse=True)
    write_page(
        path,
        day,
        rows,
        title="岗位总榜",
        summary="今日首次抓取的岗位优先，各组按分数从高到低排列。",
        columns=_COLUMNS,
        storage_key="job-ranking-status-v2:",
        legacy_key="job-ranking-applied-v1:",
    )
