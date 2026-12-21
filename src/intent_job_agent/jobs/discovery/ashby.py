"""Read and normalize a public Ashby board."""

import json
from urllib.parse import urlsplit

import httpx

from . import common
from .common import DiscoveryError, Page

_PERIODS = {"1 YEAR": "year", "1 MONTH": "month", "1 HOUR": "hour"}


def parse(item: dict, board: str) -> dict | None:
    if "isListed" in item and not isinstance(item["isListed"], bool):
        raise DiscoveryError("isListed must be a boolean")
    if item.get("isListed") is False:
        return None
    url = common.require_url(item.get("jobUrl"), "jobUrl")
    # The public API documents no separate id field; the job URL carries the posting UUID.
    external_id = common.external_id(urlsplit(url).path.rstrip("/").rsplit("/", 1)[-1])
    attributes = common.attributes(
        item,
        {
            "department": "department",
            "team": "team",
            "employmentType": "employment_type",
            "workplaceType": "workplace_type",
            "publishedAt": "published_at",
        },
    )
    if item.get("isRemote") is not None:
        if not isinstance(item["isRemote"], bool):
            raise DiscoveryError("isRemote must be a boolean")
        attributes["is_remote"] = str(item["isRemote"]).lower()
    secondary = common.records(item.get("secondaryLocations", []), "secondaryLocations")
    if secondary:
        attributes["secondary_locations"] = "; ".join(
            common.require_text(value.get("location"), "secondary location") for value in secondary
        )
    salary = None
    if item.get("compensation") is not None:
        raw = common.record(item["compensation"], "compensation")
        attributes["compensation"] = json.dumps(raw, ensure_ascii=False, sort_keys=True)
        for component in common.records(raw.get("summaryComponents", []), "summaryComponents"):
            if component.get("compensationType") == "Salary":
                salary = common.salary(
                    component.get("currencyCode"),
                    _PERIODS.get(component.get("interval")),
                    component.get("minValue"),
                    component.get("maxValue"),
                )
                break
    description = common.description_part(item, "descriptionPlain", "descriptionHtml")
    if "descriptionPlain" not in item and "descriptionHtml" not in item:
        raise DiscoveryError("Ashby posting is missing its description")
    return {
        "source_id": f"{board}:{external_id}",
        "url": url,
        "title": item.get("title"),
        "location": common.optional_text(item, "location"),
        "description": description,
        "attributes": attributes,
        "salary": salary,
    }


def fetch_page(client: httpx.Client, board: str, offset: int, timeout_seconds: float) -> Page:
    response = common.record(
        common.get_json(
            client,
            f"https://api.ashbyhq.com/posting-api/job-board/{board}",
            {"includeCompensation": "true"},
            timeout_seconds,
        ),
        "Ashby response",
    )
    return Page(common.records(response.get("jobs"), "jobs"))
