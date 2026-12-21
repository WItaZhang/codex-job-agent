"""Big-company official career sites as boards: Google, Amazon, Microsoft, Apple and
LinkedIn (the employer), each searched by the board's queries, US only, newest first.

Only public, logged-out GET endpoints the sites' own pages call, with a plain browser User-Agent and no login cookies.
A block (403, 429, ...) or a page without its data fails the whole site; it is never read as an empty result.
Search results are not complete listings, so absence from a later search says nothing about a posting closing.
Everything returned is untrusted job content.
"""

import json
import re
import time
from collections.abc import Callable
from typing import Any
from urllib.parse import urlsplit

import httpx
from bs4 import BeautifulSoup

from ..domain import Job
from ..network_experience import Paused, parsed_response, request
from .discovery import DiscoveryError, html_to_text, require_text, require_url, stable_job_id

HOSTS = {
    "google": "www.google.com",
    "amazon": "www.amazon.jobs",
    "microsoft": "apply.careers.microsoft.com",
    "apple": "jobs.apple.com",
    "linkedin": "www.linkedin.com",
}
PROVIDERS = tuple(HOSTS)
NEEDS_DETAIL = frozenset({"microsoft", "apple", "linkedin"})  # their lists carry no full text
_MIN_DELAY = {"linkedin": 6.0, "microsoft": 6.0}  # both answered 429 to requests two seconds apart
_LINKEDIN_COMPANY = "1337"  # LinkedIn's own company id
_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/130.0.0.0 Safari/537.36",
    "Accept-Language": "en-US,en;q=0.9",
}
_GOOGLE_DATA = re.compile(
    r"AF_initDataCallback\(\{key: 'ds:1', hash: '[^']*', data:(.*?), sideChannel: \{\}\}\);", re.S
)
_APPLE_DATA = re.compile(r"window\.__staticRouterHydrationData\s*=\s*JSON\.parse\((\"(?:[^\"\\]|\\.)*\")\)", re.S)

Fetch = Callable[[str, dict], httpx.Response]


def delay_for(provider: str, configured: float) -> float:
    return max(configured, _MIN_DELAY.get(provider, 0.0))


def _get(client: httpx.Client, url: str, params: dict, timeout: float) -> httpx.Response:
    try:
        response = request(client, url, params=params, timeout=timeout, follow_redirects=False, headers=_HEADERS)
    except Paused:
        raise
    except httpx.HTTPError as exc:
        raise DiscoveryError(f"Could not read {url}: {type(exc).__name__}") from exc
    if response.status_code != 200:
        # Redirects are refused too; never include response bodies in errors.
        raise DiscoveryError(f"Could not read {url}: HTTP {response.status_code}")
    return response


def _json(response: httpx.Response, name: str) -> Any:
    try:
        return response.json()
    except ValueError as exc:
        raise DiscoveryError(f"{name} is not JSON") from exc


def _at(value: Any, *path: int | str) -> Any:
    """value[path[0]][path[1]]..., or None where the shape does not reach."""
    for step in path:
        try:
            value = value[step]
        except (IndexError, KeyError, TypeError):
            return None
    return value


def _on_site(provider: str, path: Any) -> str | None:
    """The site's own URL for a posting path; None (an invalid posting) when the path is missing or leaves the host."""
    if not isinstance(path, str) or not re.fullmatch(r"/[^/\\\s][^\s]*", path):
        return None
    url = f"https://{HOSTS[provider]}{path}"
    return url if urlsplit(url).hostname == HOSTS[provider] else None


def _join(*parts: Any) -> str:
    return "\n".join(html_to_text(part) for part in parts if isinstance(part, str) and part.strip())


def _apple_data(text: str) -> dict:
    match = _APPLE_DATA.search(text)
    if match is None:
        raise DiscoveryError("Apple page has no hydration data")
    try:
        data = json.loads(json.loads(match.group(1)))
    except ValueError as exc:
        raise DiscoveryError("Apple hydration data is not JSON") from exc
    if not isinstance(data, dict):
        raise DiscoveryError("Apple hydration data is not an object")
    return data


# --- one page of one search per site: (postings as fields, whether another page may follow) ---------------------


def _google(fetch: Fetch, query: str, index: int) -> tuple[list[dict], bool]:
    text = fetch(
        "https://www.google.com/about/careers/applications/jobs/results",
        {"q": query, "location": "United States", "sort_by": "date", "page": index + 1},
    ).text
    match = _GOOGLE_DATA.search(text)
    if match is None:
        raise DiscoveryError("Google results page has no ds:1 data")
    try:
        data = json.loads(match.group(1))
    except ValueError as exc:
        raise DiscoveryError("Google ds:1 data is not JSON") from exc
    jobs, total, size = _at(data, 0) or [], _at(data, 2), _at(data, 3) or 20
    if not isinstance(jobs, list) or not isinstance(total, int):
        raise DiscoveryError("Google ds:1 data has an unexpected shape")
    found = []
    for job in jobs:
        places = [p for p in _at(job, 9) or [] if isinstance(p, list)]
        if not any(_at(p, 5) == "US" for p in places):
            continue  # source scope: US postings only
        found.append(
            {
                "id": _at(job, 0),
                "title": _at(job, 1),
                "url": f"https://www.google.com/about/careers/applications/jobs/results/{_at(job, 0)}",
                "location": "; ".join(p[0] for p in places if isinstance(_at(p, 0), str)),
                "description": _join(_at(job, 10, 1), _at(job, 3, 1), _at(job, 4, 1), _at(job, 19, 1)),
                "employer": _at(job, 7),
            }
        )
    return found, bool(jobs) and (index + 1) * size < total


def _amazon(fetch: Fetch, query: str, index: int) -> tuple[list[dict], bool]:
    data = _json(
        fetch(
            "https://www.amazon.jobs/en/search.json",
            {"base_query": query, "country": "USA", "sort": "recent", "result_limit": 100, "offset": index * 100},
        ),
        "Amazon search",
    )
    jobs, hits = _at(data, "jobs"), _at(data, "hits")
    if not isinstance(hits, int) or not isinstance(jobs, list):
        raise DiscoveryError("Amazon search has an unexpected shape")
    found = [
        {
            "id": job.get("id_icims"),
            "title": job.get("title"),
            "url": _on_site("amazon", job.get("job_path")),
            "location": job.get("normalized_location") or job.get("location") or "",
            "description": _join(
                job.get("description"),
                job.get("basic_qualifications") and "Basic qualifications\n" + job["basic_qualifications"],
                job.get("preferred_qualifications") and "Preferred qualifications\n" + job["preferred_qualifications"],
            ),
            "employer": job.get("company_name"),
        }
        for job in jobs
        if isinstance(job, dict)
    ]
    return found, bool(jobs) and (index + 1) * 100 < hits


def _microsoft(fetch: Fetch, query: str, index: int) -> tuple[list[dict], bool]:
    data = _at(
        _json(
            fetch(
                "https://apply.careers.microsoft.com/api/pcsx/search",
                {
                    "domain": "microsoft.com",
                    "query": query,
                    "location": "United States",
                    "start": index * 10,
                    "sort_by": "timestamp",
                },
            ),
            "Microsoft search",
        ),
        "data",
    )
    positions, count = _at(data, "positions"), _at(data, "count")
    if not isinstance(positions, list) or not isinstance(count, int):
        raise DiscoveryError("Microsoft search has an unexpected shape")
    found = [
        {
            "id": p.get("id"),
            "title": p.get("name"),
            "url": _on_site("microsoft", p.get("positionUrl")),
            "location": "; ".join(x for x in p.get("locations") or [] if isinstance(x, str)),
            "description": "",
            "employer": None,
        }
        for p in positions
        if isinstance(p, dict)
    ]
    return found, bool(positions) and (index + 1) * 10 < count


def _apple_place(place: dict) -> str:
    name, country = place.get("name") or "", place.get("countryName") or ""
    return f"{name}, {country}" if name and country and not country.startswith(name) else country or name


def _apple(fetch: Fetch, query: str, index: int) -> tuple[list[dict], bool]:
    text = fetch(
        "https://jobs.apple.com/en-us/search",
        {"search": query, "sort": "newest", "location": "united-states-USA", "page": index + 1},
    ).text
    search = _at(_apple_data(text), "loaderData", "search")
    results, total = _at(search, "searchResults"), _at(search, "totalRecords")
    if not isinstance(results, list) or not isinstance(total, int):
        raise DiscoveryError("Apple search data has an unexpected shape")
    found = [
        {
            "id": r.get("positionId"),
            "title": r.get("postingTitle"),
            "url": f"https://jobs.apple.com/en-us/details/{r.get('positionId')}/{r.get('transformedPostingTitle')}",
            "location": "; ".join(_apple_place(p) for p in r.get("locations") or [] if isinstance(p, dict)),
            "description": _join(r.get("jobSummary")),
            "employer": None,
        }
        for r in results
        if isinstance(r, dict)
    ]
    return found, bool(results) and (index + 1) * 20 < total


def _linkedin(fetch: Fetch, query: str, index: int) -> tuple[list[dict], bool]:
    text = fetch(
        "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search",
        {
            "keywords": query,
            "location": "United States",
            "f_C": _LINKEDIN_COMPANY,
            "f_TPR": "r604800",  # posted in the last week
            "start": index * 10,
        },
    ).text
    found = []
    soup = BeautifulSoup(text, "html.parser")
    cards = soup.select('[data-entity-urn^="urn:li:jobPosting:"]')
    if not cards and soup.get_text(strip=True):
        # Past the end the endpoint answers a doctype and an empty comment; visible text means a wall or a new page.
        raise DiscoveryError("LinkedIn page has content but no job cards")
    for card in cards:
        job_id = card["data-entity-urn"].rsplit(":", 1)[-1]
        title, place, when = (
            card.select_one(".base-search-card__title"),
            card.select_one(".job-search-card__location"),
            card.select_one("time[datetime]"),
        )
        found.append(
            {
                "id": job_id,
                "title": title.get_text(" ", strip=True) if title else None,
                "url": f"https://www.linkedin.com/jobs/view/{job_id}",
                "location": place.get_text(" ", strip=True) if place else "",
                "description": "",
                "employer": None,
                "posted_date": when["datetime"] if when else None,
            }
        )
    return found, len(cards) >= 10  # no total is reported: a short page is the last


_PAGES = {"google": _google, "amazon": _amazon, "microsoft": _microsoft, "apple": _apple, "linkedin": _linkedin}


@parsed_response
def list_site(
    provider: str,
    queries: list[str],
    *,
    company: str,
    timeout_seconds: float,
    request_delay_seconds: float,
    max_pages: int,
    client: httpx.Client | None = None,
    site_params: dict[str, str] | None = None,
) -> list[Job]:
    """Every US posting the site's searches for `queries` return, newest first, up to `max_pages` per query; a
    posting found by several queries is one job. `site_params` go into every list request, never overriding the
    adapter's own. Raises DiscoveryError on any failed or unreadable page."""
    if provider not in _PAGES:
        raise DiscoveryError(f"Unsupported career site {provider!r}; expected one of {', '.join(PROVIDERS)}")
    if not queries or not all(isinstance(q, str) and q.strip() for q in queries):
        raise DiscoveryError("A career site needs at least one nonempty search query")
    if max_pages < 1:
        raise DiscoveryError("max_pages must be at least 1")
    if client is None:
        with httpx.Client() as owned:
            return list_site(
                provider,
                queries,
                company=company,
                timeout_seconds=timeout_seconds,
                request_delay_seconds=request_delay_seconds,
                max_pages=max_pages,
                client=owned,
                site_params=site_params,
            )
    delay, sent = delay_for(provider, request_delay_seconds), [0]

    def fetch(url: str, params: dict) -> httpx.Response:
        if sent[0]:
            time.sleep(delay)
        sent[0] += 1
        return _get(client, url, {**(site_params or {}), **params}, timeout_seconds)

    jobs: dict[str, Job] = {}
    for query in queries:
        for index in range(max_pages):
            found, more = _PAGES[provider](fetch, query.strip(), index)
            for n, item in enumerate(found):
                try:
                    site_id = require_text(str(item["id"]) if item["id"] is not None else None, "posting id")
                    attributes = {"site_id": site_id}
                    if isinstance(item.get("employer"), str) and item["employer"].strip():
                        attributes["employer"] = item["employer"].strip()
                    if item.get("posted_date"):
                        attributes["posted_date"] = str(item["posted_date"])
                    job = Job(
                        id=stable_job_id(provider, f"{provider}:{site_id}"),
                        source=provider,
                        board=provider,
                        title=require_text(item["title"], "title"),
                        company=company.strip() or provider,
                        url=require_url(item["url"], "url"),
                        location=item["location"],
                        description=item["description"],
                        attributes=attributes,
                        tags=[],
                    )
                except ValueError as exc:
                    raise DiscoveryError(f"Invalid {provider} posting at page {index + 1} item {n}: {exc}") from exc
                jobs.setdefault(job.id, job)
            if not more:
                break
    return list(jobs.values())


@parsed_response
def read_detail(job: Job, *, timeout_seconds: float, client: httpx.Client | None = None) -> Job:
    """The posting with its full text from the site's detail endpoint (only sites whose lists carry none)."""
    if job.source not in NEEDS_DETAIL:
        return job
    if client is None:
        with httpx.Client() as owned:
            return read_detail(job, timeout_seconds=timeout_seconds, client=owned)
    site_id = job.attributes.get("site_id", "")
    if job.source == "microsoft":
        data = _json(
            _get(
                client,
                "https://apply.careers.microsoft.com/api/pcsx/position_details",
                {"position_id": site_id, "domain": "microsoft.com", "hl": "en"},
                timeout_seconds,
            ),
            "Microsoft position details",
        )
        text = _join(_at(data, "data", "jobDescription"))
    elif job.source == "apple":
        details = _at(_apple_data(_get(client, job.url, {}, timeout_seconds).text), "loaderData", "jobDetails")
        posting = _at(details, "jobsData") or {}
        text = _join(*(posting.get(key) for key in ("jobSummary", "description", "minimumQualifications",
                                                     "preferredQualifications")))  # fmt: skip
    else:
        page = _get(client, f"https://www.linkedin.com/jobs-guest/jobs/api/jobPosting/{site_id}", {}, timeout_seconds)
        markup = BeautifulSoup(page.text, "html.parser").select_one(".show-more-less-html__markup")
        text = html_to_text(markup.decode_contents()) if markup else ""
    if not text:
        raise DiscoveryError(f"{job.source} detail has no description")
    return job.model_copy(update={"description": text})
