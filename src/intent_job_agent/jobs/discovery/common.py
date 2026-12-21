"""Shared feed validation and transport. Never follow a link taken from a posting here."""

import hashlib
import html
import ipaddress
import json
import re
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import httpx
from bs4 import BeautifulSoup

from ...domain import Salary
from ...network_experience import Paused, request

_BOARD_TOKEN = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}\Z")
# A board name may also hold a dot, like a domain name (Ashby's `affinity.co`); never first, so no `.` or `..`.
BOARD = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}\Z")
_HOST_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\Z")


@dataclass(frozen=True)
class Page:
    items: list[dict]
    more: bool = False


class DiscoveryError(ValueError):
    """A feed could not be fetched or fully interpreted; no partial result."""


def require_text(value: Any, name: str, *, allow_empty: bool = False) -> str:
    if not isinstance(value, str) or (not allow_empty and not value.strip()):
        raise DiscoveryError(f"{name} must be {'a' if allow_empty else 'a nonempty'} string")
    return value.strip()


def require_url(value: Any, name: str) -> str:
    """Require a public-looking HTTPS URL, without resolving or fetching it."""
    value = require_text(value, name)
    if re.search(r"[\s\\\x00-\x1f\x7f]", value):
        raise DiscoveryError(f"{name} contains whitespace, a control character, or a backslash")
    try:
        parsed = urlsplit(value)
        host = parsed.hostname or ""
        port = parsed.port
    except ValueError as exc:
        raise DiscoveryError(f"{name} is not a valid URL") from exc
    if parsed.scheme != "https" or not host or parsed.username is not None or parsed.password is not None:
        raise DiscoveryError(f"{name} must be HTTPS without credentials")
    if port not in (None, 443) or "." not in host or host.endswith((".localhost", ".local", ".internal")):
        raise DiscoveryError(f"{name} must use a public DNS hostname and the default HTTPS port")
    try:
        ipaddress.ip_address(host)
    except ValueError:
        pass
    else:
        raise DiscoveryError(f"{name} must not contain an IP address")
    if not all(_HOST_LABEL.fullmatch(label) for label in host.split(".")):
        raise DiscoveryError(f"{name} contains an invalid hostname")
    # Fragments are browser-local; query parameters may carry job identity.
    return urlunsplit(("https", host, parsed.path or "/", parsed.query, ""))


def html_to_text(value: str) -> str:
    soup = BeautifulSoup(value, "html.parser")
    for element in soup(["script", "style"]):
        element.decompose()
    lines = [re.sub(r"[\t \xa0]+", " ", line).strip() for line in soup.get_text("\n").splitlines()]
    return "\n".join(line for line in lines if line)


def stable_job_id(provider: str, source_id: str) -> str:
    """Stable ID from the board-qualified posting id, so a posting survives URL changes."""
    identity = json.dumps([provider, source_id], ensure_ascii=False, separators=(",", ":"))
    return "job_" + hashlib.sha256(identity.encode("utf-8")).hexdigest()


def records(value: Any, name: str) -> list[dict]:
    if not isinstance(value, list) or not all(isinstance(item, dict) for item in value):
        raise DiscoveryError(f"{name} must be an array of objects")
    return value


def record(value: Any, name: str) -> dict:
    if not isinstance(value, dict):
        raise DiscoveryError(f"{name} must be an object")
    return value


def optional_text(data: dict, key: str) -> str:
    value = data.get(key)
    return "" if value is None else require_text(value, key, allow_empty=True)


def description_part(data: dict, plain_key: str, html_key: str) -> str:
    """Keep literal angle brackets in documented plain-text response fields."""
    plain = optional_text(data, plain_key)
    return html.escape(plain) if plain else optional_text(data, html_key)


def attributes(data: dict, fields: dict[str, str]) -> dict[str, str]:
    return {target: text for source, target in fields.items() if (text := optional_text(data, source))}


def external_id(value: Any) -> str:
    if isinstance(value, int) and not isinstance(value, bool):
        value = str(value)
    if not isinstance(value, str) or not _BOARD_TOKEN.fullmatch(value):
        raise DiscoveryError("Posting id must be a nonempty alphanumeric, underscore, or hyphen token")
    return value


def number(value: Any) -> float | None:
    return value if isinstance(value, int | float) and not isinstance(value, bool) else None


def salary(currency: Any, period: str | None, low: Any, high: Any) -> Salary | None:
    """Structured pay when the feed states currency, period and at least one bound; otherwise unknown."""
    low, high = number(low), number(high)
    if not isinstance(currency, str) or not currency or period is None or (low is None and high is None):
        return None
    return Salary(currency=currency, period=period, min=low, max=high)


def get_json(client: httpx.Client, url: str, params: dict, timeout: float) -> Any:
    try:
        response = request(
            client, url, params=params, timeout=timeout, follow_redirects=False, headers={"Accept": "application/json"}
        )
        response.raise_for_status()
        return response.json()
    except Paused:
        raise
    except (httpx.HTTPError, ValueError) as exc:
        # No fallback to an empty list; never include response bodies in errors.
        raise DiscoveryError(f"Could not read public board {url}: {type(exc).__name__}") from exc
