"""Read and normalize a SmartRecruiters board."""

from urllib.parse import urlsplit

import httpx

from ...domain import Job
from ...network_experience import parsed_response
from . import common
from .common import BOARD, DiscoveryError, Page

_PAGE_SIZE = 100
_LABELS = {
    "department": "department",
    "function": "function",
    "typeOfEmployment": "employment_type",
    "experienceLevel": "experience_level",
}
# A SmartRecruiters detail's text sections, company context first.
_SECTIONS = ("companyDescription", "jobDescription", "qualifications", "additionalInformation")


def parse(item: dict, board: str) -> dict:
    """A list entry carries no text; `read_detail` reads it for the postings worth keeping."""
    external_id = common.external_id(item.get("id"))
    place = common.record(item.get("location", {}), "location")
    parts = common.optional_text(place, "fullLocation").split(",")  # the feed may leave a part empty
    if not any(part.strip() for part in parts):
        parts = [common.optional_text(place, key) for key in ("city", "region", "country")]
    location = ", ".join(part.strip() for part in parts if part.strip())
    attributes = {
        target: label
        for source, target in _LABELS.items()
        if item.get(source) is not None
        and (label := common.optional_text(common.record(item[source], source), "label"))
    }
    attributes.update(common.attributes(item, {"releasedDate": "published_at"}))
    if country := common.optional_text(place, "country"):
        attributes["country"] = country.upper()
    remote, hybrid = place.get("remote"), place.get("hybrid")
    if isinstance(remote, bool) and isinstance(hybrid, bool):
        attributes["workplace_type"] = "hybrid" if hybrid else "remote" if remote else "onsite"
    return {
        "source_id": f"{board}:{external_id}",
        # The public page resolves by posting id alone.
        "url": f"https://jobs.smartrecruiters.com/{board}/{external_id}",
        "title": item.get("name"),
        "location": location,
        "description": "",
        "attributes": attributes,
        "salary": None,
    }


@parsed_response
def read_detail(job: Job, *, timeout_seconds: float, client: httpx.Client | None = None) -> Job:
    """A SmartRecruiters posting with the text its list entry lacks; raises rather than return it without."""
    if job.source != "smartrecruiters" or not BOARD.fullmatch(job.board):
        raise DiscoveryError("Only SmartRecruiters postings need a detail read")
    if client is None:
        with httpx.Client() as owned:
            return read_detail(job, timeout_seconds=timeout_seconds, client=owned)
    posting = common.external_id(urlsplit(job.url).path.rsplit("/", 1)[-1])
    detail = common.record(
        common.get_json(
            client, f"https://api.smartrecruiters.com/v1/companies/{job.board}/postings/{posting}", {}, timeout_seconds
        ),
        "SmartRecruiters posting",
    )
    try:
        sections = common.record(common.record(detail.get("jobAd"), "jobAd").get("sections"), "sections")
        parts = [
            common.optional_text(common.record(sections[key], key), "text")
            for key in _SECTIONS
            if sections.get(key) is not None
        ]
    except ValueError as exc:
        raise DiscoveryError(f"Invalid smartrecruiters/{job.board} posting {posting}: {exc}") from exc
    return job.model_copy(update={"description": common.html_to_text("\n".join(part for part in parts if part))})


def fetch_page(client: httpx.Client, board: str, offset: int, timeout_seconds: float) -> Page:
    page = common.record(
        common.get_json(
            client,
            f"https://api.smartrecruiters.com/v1/companies/{board}/postings",
            {"limit": _PAGE_SIZE, "offset": offset},
            timeout_seconds,
        ),
        "SmartRecruiters response",
    )
    items = common.records(page.get("content"), "content")
    total = page.get("totalFound")
    if isinstance(total, bool) or not isinstance(total, int):
        raise DiscoveryError("SmartRecruiters totalFound must be an integer")
    return Page(items, more=len(items) >= _PAGE_SIZE and offset + len(items) < total)
