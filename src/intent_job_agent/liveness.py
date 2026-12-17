"""Whether a job is still open, checked before an apply step opens a browser for it (specs/apply-liveness.md).

Read-only GETs without login or browser cookies. Pages are untrusted: only compared against the configured status
codes, query keys and phrases, never passed on. Anything that cannot be told is "unknown" and the job runs as before.
"""

import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal
from urllib.parse import parse_qs, urlsplit

import httpx

from .config import ApplyLiveness
from .discovery import PROVIDERS as LIST_PROVIDERS
from .discovery import _html_to_text, fetch_board
from .domain import BOARD_SOURCES, Job

State = Literal["open", "closed", "unknown"]


@dataclass(frozen=True)
class Verdict:
    state: State
    evidence: str  # a code-made reason (specs/apply-liveness.md section 2), never page text


_LOCALE = re.compile(r"[a-z]{2}-[A-Z]{2}")
_WORKDAY_HOSTS = ("myworkdayjobs.com", "myworkdaysite.com")


def new_client(settings: ApplyLiveness) -> httpx.Client:
    """A fresh client per job: no cookie a site set carries over to the next one."""
    return httpx.Client(
        headers={"User-Agent": settings.user_agent, "Accept-Language": "en-US,en;q=0.9"},
        timeout=settings.timeout_seconds,
    )


def pause(seconds: float) -> None:
    """The wait between two requests (looked up at each call, so tests can make it instant)."""
    time.sleep(seconds)


def _host_in(host: str, domains) -> bool:
    return any(host == d or host.endswith("." + d) for d in domains)


def _segments(path: str) -> list[str]:
    return [part for part in path.split("/") if part]


def workday_api(url: str) -> str | None:
    """The public endpoint a Workday job page itself calls for the posting, or None for any other address."""
    parts = urlsplit(url)
    host = parts.hostname or ""
    if not _host_in(host, _WORKDAY_HOSTS):
        return None
    path = _segments(parts.path)
    if path and _LOCALE.fullmatch(path[0]):
        path = path[1:]
    if len(path) >= 3 and path[0] == "recruiting":  # wd1.myworkdaysite.com/recruiting/<tenant>/<site>/job/...
        tenant, site, rest = path[1], path[2], path[3:]
    elif path:
        tenant, site, rest = host.split(".")[0], path[0], path[1:]
    else:
        return None
    if len(rest) < 2 or rest[0] != "job":
        return None
    if "apply" in rest[2:]:
        rest = rest[: rest.index("apply", 2)]
    return f"https://{host}/wday/cxs/{tenant}/{site}/{'/'.join(rest)}"


def _normalized(text: str) -> str:
    return " ".join(text.replace("’", "'").casefold().split())


def judge_page(settings: ApplyLiveness, start: str, response: httpx.Response, body: str) -> Verdict:
    """A page reached by following redirects from `start`, judged by its final status, address and visible text."""
    status = response.status_code
    if status in settings.closed_statuses:
        return Verdict("closed", f"http_{status}")
    final = urlsplit(str(response.url))
    if response.history:
        keys = parse_qs(final.query, keep_blank_values=True)
        for key in settings.closed_query_keys:
            if key in keys:
                return Verdict("closed", f"redirect_{key}")
        before, after = _segments(urlsplit(start).path), _segments(final.path)
        if final.hostname == urlsplit(start).hostname and len(after) < len(before) and before[: len(after)] == after:
            return Verdict("closed", "redirect_parent")
    if not 200 <= status < 300:
        return Verdict("unknown", f"http_{status}")
    kind = response.headers.get("content-type", "text/html")
    if "html" in kind or kind.startswith("text/"):
        text = _normalized(_html_to_text(body) if "html" in kind else body)
        if any(_normalized(phrase) in text for phrase in settings.closed_phrases):
            return Verdict("closed", "phrase")
    return Verdict("unknown", "no_signal")


class Checker:
    """One apply step's checks: a board's live list is fetched once per step, requests are spaced."""

    def __init__(
        self,
        settings: ApplyLiveness,
        *,
        execution_mode: str = "legacy",
        client_factory: Callable[[], httpx.Client] | None = None,
        sleep: Callable[[float], None] | None = None,
        clock: Callable[[], float] = time.monotonic,
    ):
        self.settings, self.execution_mode = settings, execution_mode
        self.client_factory = client_factory or (lambda: new_client(settings))
        self.sleep = sleep or (lambda seconds: pause(seconds))
        self.clock = clock
        self.boards: dict[tuple[str, str], set[str] | None] = {}  # None: the list could not be fetched
        self.last: float | None = None

    def __call__(self, job: Job, store) -> Verdict:
        if not self.settings.enabled:
            return Verdict("unknown", "disabled")
        if self.execution_mode == "local_only":
            return Verdict("unknown", "local_only")
        if job.source in LIST_PROVIDERS:
            listed = self._board_list(job)
            if listed is not None:
                return Verdict("open" if job.id in listed else "closed", "board_list")
        if job.source in BOARD_SOURCES:
            if store.dropped_from_board(job):
                return Verdict("closed", "board_snapshot")
            return Verdict("unknown", "board_snapshot")
        return self._page(job.attributes.get("application_url") or job.url)

    def _wait(self) -> None:
        if self.last is not None:
            left = self.settings.request_delay_seconds - (self.clock() - self.last)
            if left > 0:
                self.sleep(left)
        self.last = self.clock()

    def _board_list(self, job: Job) -> set[str] | None:
        key = (job.source, job.board)
        if key not in self.boards:
            self._wait()
            try:
                with self.client_factory() as client:
                    jobs = fetch_board(
                        job.source,
                        job.board,
                        company=job.company,
                        timeout_seconds=self.settings.timeout_seconds,
                        client=client,
                    )
                self.boards[key] = {listed.id for listed in jobs}
            except Exception:  # noqa: BLE001 - no list: fall back to the snapshot
                self.boards[key] = None
        return self.boards[key]

    def _page(self, url: str) -> Verdict:
        parts = urlsplit(url)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            return Verdict("unknown", "no_url")
        if _host_in(parts.hostname, self.settings.skip_hosts):
            return Verdict("unknown", "skipped_host")
        api = workday_api(url)
        self._wait()
        try:
            with self.client_factory() as client:
                if api is not None:
                    response = client.get(api, headers={"Accept": "application/json"})
                    return Verdict(
                        {404: "closed", 200: "open"}.get(response.status_code, "unknown"),
                        f"workday_{response.status_code}",
                    )
                with client.stream("GET", url, follow_redirects=True) as response:
                    body = b""
                    for chunk in response.iter_bytes():
                        body += chunk
                        if len(body) >= self.settings.max_body_bytes:
                            break
                    text = body[: self.settings.max_body_bytes].decode(response.encoding or "utf-8", errors="replace")
                    return judge_page(self.settings, url, response, text)
        except httpx.HTTPError:
            return Verdict("unknown", "network_error")
