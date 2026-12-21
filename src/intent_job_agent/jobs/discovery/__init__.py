"""Read-only public ATS feeds (Greenhouse, Lever, Ashby, SmartRecruiters, Workable), normalized into untagged jobs.

Adapted from `src/applypilot_agent/discovery.py` on this repository's `main` branch (see NOTICE.md).

Protocol references (checked 2026-10-02 for the original):
https://docs.greenhouse.io/job-board.html
https://github.com/lever/postings-api
https://developers.ashbyhq.com/docs/public-job-posting-api
https://developers.smartrecruiters.com/docs/posting-api and Workable's account widget API (both checked 2026-12-17
against live boards)

Only explicit board tokens are fetched, from fixed HTTPS API origins. Returned job URLs are validated
but never fetched. A feed error fails the whole board, so an outage is never mistaken for an empty
board. Everything returned is untrusted job content: it is shown to the agent for tagging only.
"""

import math
from contextlib import nullcontext

import httpx

from ...domain import Job
from ...network_experience import parsed_response
from . import ashby, greenhouse, lever, smartrecruiters, workable
from .common import BOARD, DiscoveryError, html_to_text, require_text, require_url, stable_job_id
from .smartrecruiters import read_detail as read_detail

CONFIGURED_COMPANY = "configured_company"
_FEEDS = {
    "greenhouse": greenhouse,
    "lever": lever,
    "ashby": ashby,
    "smartrecruiters": smartrecruiters,
    "workable": workable,
}
PROVIDERS = tuple(_FEEDS)


def _job(data: dict, provider: str, board: str, company: str) -> Job:
    # Only the trusted board configuration can vouch for a company.
    if company:
        data["attributes"][CONFIGURED_COMPANY] = company
    return Job(
        id=stable_job_id(provider, data["source_id"]),
        source=provider,
        board=board,
        title=require_text(data["title"], "title"),
        company=company or board,
        url=require_url(data["url"], "url"),
        location=data["location"],
        description=html_to_text(data["description"]),
        attributes=data["attributes"],
        salary=data["salary"],
        tags=[],
    )


def _add_page(jobs: dict[str, Job], items: list[dict], provider: str, board: str, company: str) -> None:
    parse = _FEEDS[provider].parse
    for index, item in enumerate(items):
        try:
            data = parse(item, board)
            if data is None:  # the source explicitly marked this posting unlisted
                continue
            job = _job(data, provider, board, company)
            if job.id in jobs and jobs[job.id] != job:
                raise DiscoveryError(f"Conflicting duplicate posting {data['source_id']}")
            jobs[job.id] = job
        except ValueError as exc:
            raise DiscoveryError(f"Invalid {provider}/{board} posting at batch index {index}: {exc}") from exc


@parsed_response
def fetch_board(
    provider: str, board: str, *, company: str, timeout_seconds: float, client: httpx.Client | None = None
) -> list[Job]:
    """Fetch one entire public board as untagged jobs, raising on HTTP, shape or pagination failures.

    `board` is a token, never a URL. Ashby's explicitly unlisted jobs are excluded. An injected
    client stays owned by the caller.
    """
    if provider not in PROVIDERS:
        raise DiscoveryError(f"Unsupported board type {provider!r}; expected one of {', '.join(PROVIDERS)}")
    if not isinstance(board, str) or not BOARD.fullmatch(board):
        raise DiscoveryError("board must be a 1-128 character alphanumeric, underscore, hyphen, or dot token")
    if isinstance(timeout_seconds, bool) or not isinstance(timeout_seconds, int | float):
        raise DiscoveryError("timeout_seconds must be a finite positive number")
    if not math.isfinite(timeout_seconds) or timeout_seconds <= 0:
        raise DiscoveryError("timeout_seconds must be a finite positive number")

    feed = _FEEDS[provider]
    jobs: dict[str, Job] = {}
    offset = 0
    with httpx.Client() if client is None else nullcontext(client) as http:
        while True:
            page = feed.fetch_page(http, board, offset, timeout_seconds)
            previous = len(jobs)
            _add_page(jobs, page.items, provider, board, company.strip())
            if not page.more:
                return list(jobs.values())
            if len(jobs) == previous:
                label = "SmartRecruiters" if provider == "smartrecruiters" else provider.title()
                raise DiscoveryError(f"{label} pagination made no progress; refusing a partial or repeated feed")
            offset += len(page.items)
