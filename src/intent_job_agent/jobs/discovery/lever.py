"""Read and normalize a Lever board."""

import html
import json

import httpx

from . import common
from .common import DiscoveryError, Page

_PAGE_SIZE = 100
_PERIODS = {"per-year-salary": "year", "per-month-salary": "month", "per-hour-wage": "hour"}


def parse(item: dict, board: str) -> dict:
    categories = common.record(item.get("categories", {}), "categories")
    attributes = common.attributes(
        categories, {"commitment": "employment_type", "team": "team", "department": "department"}
    )
    attributes.update(common.attributes(item, {"country": "country", "workplaceType": "workplace_type"}))
    description = common.description_part(item, "descriptionPlain", "description")
    if not description:
        description = "\n".join(
            filter(
                None,
                [
                    common.description_part(item, "openingPlain", "opening"),
                    common.description_part(item, "descriptionBodyPlain", "descriptionBody"),
                ],
            )
        )
    parts = [description]
    for section in common.records(item.get("lists", []), "lists"):
        parts.extend(
            [
                html.escape(common.require_text(section.get("text"), "list title", allow_empty=True)),
                common.require_text(section.get("content"), "list content", allow_empty=True),
            ]
        )
    parts.extend(
        [
            common.description_part(item, "additionalPlain", "additional"),
            common.description_part(item, "salaryDescriptionPlain", "salaryDescription"),
        ]
    )
    salary = None
    if item.get("salaryRange") is not None:
        raw = common.record(item["salaryRange"], "salaryRange")
        attributes["salary_range"] = json.dumps(raw, ensure_ascii=False, sort_keys=True)
        salary = common.salary(raw.get("currency"), _PERIODS.get(raw.get("interval")), raw.get("min"), raw.get("max"))
    locations = categories.get("allLocations")
    if locations is not None:
        if not isinstance(locations, list) or not all(isinstance(value, str) for value in locations):
            raise DiscoveryError("allLocations must be an array of strings")
        attributes["all_locations"] = "; ".join(locations)
    return {
        "source_id": f"{board}:{common.external_id(item.get('id'))}",
        "url": item.get("hostedUrl"),
        "title": item.get("text"),
        "location": common.optional_text(categories, "location"),
        "description": "\n".join(part for part in parts if part),
        "attributes": attributes,
        "salary": salary,
    }


def fetch_page(client: httpx.Client, board: str, offset: int, timeout_seconds: float) -> Page:
    items = common.records(
        common.get_json(
            client,
            f"https://api.lever.co/v0/postings/{board}",
            {"mode": "json", "skip": offset, "limit": _PAGE_SIZE},
            timeout_seconds,
        ),
        "Lever response",
    )
    return Page(items, more=len(items) >= _PAGE_SIZE)
