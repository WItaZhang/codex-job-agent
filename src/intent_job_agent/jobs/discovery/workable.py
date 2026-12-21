"""Read and normalize a Workable board."""

import json

import httpx

from . import common
from .common import DiscoveryError, Page


def _workable_place(place: dict) -> str:
    region = common.optional_text(place, "region") or common.optional_text(place, "state")
    return ", ".join(
        part for part in (common.optional_text(place, "city"), region, common.optional_text(place, "country")) if part
    )


def parse(item: dict, board: str) -> dict:
    """`locations` holds every place of a posting the feed fanned out (see `_fold_workable`)."""
    places = [place for place in item["locations"] if place.get("hidden") is not True] or [item]
    attributes = common.attributes(
        item, {"department": "department", "employment_type": "employment_type", "published_on": "published_at"}
    )
    codes = [code.upper() for place in places if (code := common.optional_text(place, "countryCode"))]
    if codes:
        attributes["country"] = "; ".join(dict.fromkeys(codes))
    if item.get("telecommuting") is not None:
        if not isinstance(item["telecommuting"], bool):
            raise DiscoveryError("telecommuting must be a boolean")
        attributes["is_remote"] = str(item["telecommuting"]).lower()
    return {
        "source_id": f"{board}:{common.external_id(item.get('shortcode'))}",
        "url": item.get("shortlink") or item.get("url"),
        "title": item.get("title"),
        "location": "; ".join(dict.fromkeys(text for place in places if (text := _workable_place(place)))),
        "description": common.optional_text(item, "description"),
        "attributes": attributes,
        "salary": None,
    }


def _fold_workable(items: list[dict]) -> list[dict]:
    """The widget lists a multi-location posting once per place under one shortcode: one posting, all places."""
    folded: dict[str, dict] = {}
    for item in items:
        places = common.records(item.get("locations", []), "locations")
        first = folded.setdefault(json.dumps(item.get("shortcode")), {**item, "locations": []})
        first["locations"] = [*first["locations"], *places]
    return list(folded.values())


def fetch_page(client: httpx.Client, board: str, offset: int, timeout_seconds: float) -> Page:
    response = common.record(
        common.get_json(
            client, f"https://apply.workable.com/api/v1/widget/accounts/{board}", {"details": "true"}, timeout_seconds
        ),
        "Workable response",
    )
    return Page(_fold_workable(common.records(response.get("jobs"), "jobs")))
