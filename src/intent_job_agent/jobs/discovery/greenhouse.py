"""Read and normalize a Greenhouse board."""

import html

import httpx

from . import common
from .common import DiscoveryError, Page


def parse(item: dict, board: str) -> dict:
    location = common.record(item.get("location", {}), "location")
    departments = common.records(item.get("departments", []), "departments")
    attributes = common.attributes(item, {"updated_at": "updated_at"})
    if departments:
        attributes["department"] = "; ".join(
            common.require_text(value.get("name"), "department name") for value in departments
        )
    # Greenhouse documents entity-encoded HTML, sometimes nested; decode only this provider's HTML.
    content = common.require_text(item.get("content"), "content", allow_empty=True)
    while (decoded := html.unescape(content)) != content:
        content = decoded
    return {
        "source_id": f"{board}:{common.external_id(item.get('id'))}",
        "url": item.get("absolute_url"),
        "title": item.get("title"),
        "location": common.optional_text(location, "name"),
        "description": content,
        "attributes": attributes,
        "salary": None,
    }


def fetch_page(client: httpx.Client, board: str, offset: int, timeout_seconds: float) -> Page:
    response = common.record(
        common.get_json(
            client, f"https://boards-api.greenhouse.io/v1/boards/{board}/jobs", {"content": "true"}, timeout_seconds
        ),
        "Greenhouse response",
    )
    items = common.records(response.get("jobs"), "jobs")
    if "meta" in response:
        total = common.record(response["meta"], "meta").get("total")
        if isinstance(total, bool) or not isinstance(total, int) or total != len(items):
            raise DiscoveryError("Greenhouse meta.total does not match the returned job count")
    return Page(items)
