"""The SimplifyJobs New-Grad list (specs/newgrad-alerts.md §1), read at run time for the user's own use.

The list's repository has no license: nothing from it is stored in this repository, and tests use synthetic data.
Everything it returns is untrusted job content.
"""

import re
from collections import Counter
from datetime import UTC, datetime, timedelta

import httpx

from .applypilot_bridge import Listing
from .config import Settings
from .network_experience import Guard
from .pretag import _locations, _region

SOURCE = "simplify_newgrad"
_US_SHORT = {"nyc", "sf", "south sf", "la"}  # the list's own abbreviations
_REMOTE_IN = re.compile(r"^remote in\s+", re.IGNORECASE)


class SimplifyError(ValueError):
    """The list could not be downloaded or is not a JSON array; nothing is imported."""


def _country(place: str) -> str | None:
    """The country one of the list's places names, or None when it cannot be read."""
    text = _REMOTE_IN.sub("", place.strip())
    if text.casefold() in _US_SHORT or _region("us", text):
        return "us"
    parts = [part.strip() for part in text.split(",")]
    for candidate in dict.fromkeys((text, ", ".join(parts[-2:]))):
        refs, _, read = _locations(candidate)
        if read:
            countries = {ref.split(".")[1] for ref in refs}
            return "us" if "us" in countries else sorted(countries)[0]
    return None


def in_us_or_unknown(places: list[str]) -> bool:
    """A place in the US, or no place that can be read at all."""
    countries = [_country(place) for place in places]
    return "us" in countries or not any(countries)


def _listing(item: dict) -> Listing:
    url, title, company = item.get("url"), item.get("title"), item.get("company_name")
    places = item.get("locations") or []
    if not isinstance(url, str) or not re.match(r"https?://\S+$", url, re.IGNORECASE):
        raise ValueError("url")
    if not isinstance(title, str) or not title.strip() or not isinstance(company, str | None):
        raise ValueError("title")
    if not isinstance(places, list) or not all(isinstance(place, str) for place in places):
        raise ValueError("locations")
    degrees = item.get("degrees") or []
    attributes = {
        "sponsorship": item.get("sponsorship"),
        "date_posted": datetime.fromtimestamp(item["date_posted"], UTC).date().isoformat(),
        "category": item.get("category"),
        "degrees": "; ".join(d for d in degrees if isinstance(d, str)) if isinstance(degrees, list) else None,
    }
    return Listing(
        url=url,
        title=" ".join(title.split()),
        company=(company or "").strip(),
        location="; ".join(place.strip() for place in places if place.strip()),
        source=SOURCE,
        site=SOURCE,
        application_url=url,
        attributes={
            key: value.strip() for key, value in attributes.items() if isinstance(value, str) and value.strip()
        },
    )


def select(items: list, *, now: datetime, max_age_days: int) -> tuple[list[Listing], Counter]:
    """The postings worth importing, and how many were left out for each reason."""
    oldest = (now - timedelta(days=max_age_days)).timestamp()
    kept, dropped = [], Counter()
    for item in items:
        posted = item.get("date_posted") if isinstance(item, dict) else None
        if not isinstance(posted, int | float) or isinstance(posted, bool):
            dropped["invalid"] += 1
        elif item.get("active") is not True or item.get("is_visible") is not True:
            dropped["inactive"] += 1
        elif posted < oldest:
            dropped["old"] += 1
        else:
            try:
                listing = _listing(item)
            except (ValueError, OverflowError, OSError):
                dropped["invalid"] += 1
                continue
            if in_us_or_unknown(item.get("locations") or []):
                kept.append(listing)
            else:
                dropped["outside_us"] += 1
    return kept, dropped


def download(settings: Settings, data_dir, client: httpx.Client) -> list:
    """The whole list, through the network guard. Raises on HTTP errors or anything but a JSON array."""
    url, guard = settings.discovery.simplify_newgrad.url, Guard.local(data_dir)
    attempt = guard.begin(url, "fetch")
    try:
        response = client.get(url, timeout=settings.discovery.timeout_seconds, follow_redirects=False)
    except Exception:
        guard.finish(attempt, "transient")
        raise
    status = response.status_code
    result = "rate_limit" if status == 429 else ("transient" if status >= 500 else "success")
    guard.finish(attempt, result, retry_after=response.headers.get("Retry-After"))
    if status != 200:
        raise SimplifyError(f"HTTP {status} from {url}")
    try:
        items = response.json()
    except ValueError as error:
        raise SimplifyError(f"{url} is not JSON") from error
    if not isinstance(items, list):
        raise SimplifyError(f"{url} is not a JSON array")
    return items
