"""Runs ApplyPilot's vendored discovery and enrichment, then imports what they found as untagged jobs.

ApplyPilot's code keeps its own working database (`data/local/applypilot/applypilot.db`, its original
schema). `sync` copies new postings from there into this project's store and refreshes the text of
jobs that are not tagged or shown yet, or that are not shown and had no text, and the location of jobs nobody
has seen or acted on yet (spec section 10, slice 2c items 18-19). Everything ApplyPilot collects is untrusted
job content.
"""

import hashlib
import json
import logging
import os
import re
import sqlite3
from contextlib import closing, contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlsplit

import httpx
import yaml

from .config import Settings
from .domain import InvariantError, Job, Salary
from .pretag import read_locations
from .store import Store

SOURCES = ("jobspy", "workday", "smartextract", "simplify_newgrad")
# Sources that give a list without job text; their rows are staged by `stage` (specs/newgrad-alerts.md).
LISTING_SOURCES = ("simplify_newgrad", "linkedin_alert")
LLM_ENV = ("GEMINI_API_KEY", "OPENAI_API_KEY", "LLM_URL")  # ApplyPilot's provider variables
_SALARY = re.compile(r"^([A-Z]{3}|\$)?([\d,]+(?:\.\d+)?)(?:-(?:[A-Z]{3}|\$)?([\d,]+(?:\.\d+)?))?(?:/(\w+))?$")
_PERIODS = {"yearly": "year", "monthly": "month", "hourly": "hour"}
# What ApplyPilot's sources store for a missing value: str(None) from its JobSpy storage, "null" from its
# enrichment's LLM step, "nan" from pandas.
_PLACEHOLDERS = {"none", "null", "nan"}
# The statuses ApplyPilot's smartextract gives a site it read through; any other (its *_ERROR ones, and
# SITE_ERROR here) is a failed site.
_SITE_READ = ("PASS", "PARTIAL", "FAIL")
_ERROR_CHARS = 300


def staging_dir(data_dir: Path, settings: Settings) -> Path:
    return Path(data_dir) / settings.discovery.applypilot_dir


@dataclass(frozen=True)
class Listing:
    """A posting from a list without its text, staged beside ApplyPilot's rows."""

    url: str
    title: str
    company: str
    location: str
    source: str  # one of LISTING_SOURCES; also the row's strategy
    site: str  # "linkedin" keeps a LinkedIn job on the same path as JobSpy's LinkedIn rows
    application_url: str = ""
    attributes: dict[str, str] = field(default_factory=dict)


def stage(path: Path, listings: list[Listing]) -> dict:
    """Add listings to the working DB as rows without their text (specs/newgrad-alerts.md); a link already
    there is left as it is. The DB must exist (`configure`)."""
    now, new = datetime.now(UTC).isoformat(), 0
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("CREATE TABLE IF NOT EXISTS intent_agent_company (url TEXT PRIMARY KEY, company TEXT)")
        db.execute(
            "CREATE TABLE IF NOT EXISTS intent_agent_listing (url TEXT PRIMARY KEY, source TEXT, attributes TEXT)"
        )
        for item in listings:
            inserted = db.execute(
                "INSERT OR IGNORE INTO jobs (url, title, location, site, strategy, discovered_at, application_url) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (item.url, item.title, item.location, item.site, item.source, now, item.application_url or None),
            ).rowcount
            if not inserted:
                continue
            new += 1
            if item.company:
                db.execute("INSERT OR IGNORE INTO intent_agent_company VALUES (?, ?)", (item.url, item.company))
            db.execute(
                "INSERT OR REPLACE INTO intent_agent_listing VALUES (?, ?, ?)",
                (item.url, item.source, json.dumps(item.attributes, ensure_ascii=False, sort_keys=True)),
            )
    return {"new": new, "already_staged": len(listings) - new}


def llm_configured() -> bool:
    return llm_provider() is not None


def llm_provider() -> str | None:
    """Which provider ApplyPilot's client would use (its precedence: a local URL, then Gemini, then OpenAI)."""
    if os.environ.get("LLM_URL"):
        return "local"
    if os.environ.get("GEMINI_API_KEY"):
        return "gemini"
    if os.environ.get("OPENAI_API_KEY"):
        return "openai"
    return None


def setup_status(data_dir: Path, settings: Settings) -> dict:
    """What discovery will use, without revealing any secret."""
    if settings.execution_mode == "local_only":
        return {"execution_mode": "local_only", "network_enabled": False, "data_dir": str(data_dir)}
    from .vendor.applypilot import config

    data_dir = Path(data_dir)
    config.load_env(data_dir / ".env")

    def own_or_default(name: str) -> str:
        return "yours" if (data_dir / name).is_file() else "ApplyPilot defaults"

    return {
        "searches_yaml": (data_dir / "searches.yaml").is_file(),
        "employers_yaml": own_or_default("employers.yaml"),
        "sites_yaml": own_or_default("sites.yaml"),
        "boards_yaml": (data_dir / settings.discovery.boards_file).is_file(),
        "llm_provider": llm_provider(),
        "proxy": bool(os.environ.get(settings.discovery.proxy_env)),
        "env_file": str(data_dir / ".env"),
        "linkedin_alerts": settings.discovery.linkedin_alerts.model_dump(),
    }


def configure(data_dir: Path, settings: Settings) -> Path:
    """Point the vendored modules at the user's files: searches.yaml, optional sites.yaml and
    employers.yaml (ApplyPilot's bundled lists otherwise), .env for LLM keys, and the working DB."""
    settings.require_external("vendor discovery configuration", data_dir)
    from .vendor.applypilot import config, database
    from .vendor.applypilot.discovery import jobspy, smartextract, workday
    from .vendor.applypilot.enrichment import detail

    data_dir = Path(data_dir)
    stage = staging_dir(data_dir, settings)
    (stage / "config").mkdir(parents=True, exist_ok=True)
    config.load_env(data_dir / ".env")
    config.APP_DIR = stage
    config.DB_PATH = stage / "applypilot.db"
    config.CONFIG_DIR = stage / "config"
    config.SEARCH_CONFIG_PATH = data_dir / "searches.yaml"
    # Names the vendored modules imported directly.
    database.DB_PATH = detail.DB_PATH = config.DB_PATH
    workday.CONFIG_DIR = smartextract.CONFIG_DIR = config.CONFIG_DIR

    sites = yaml.safe_load((config.PACKAGE_DATA / "sites.yaml").read_text(encoding="utf-8"))
    if (data_dir / "sites.yaml").is_file():
        sites["sites"] = (yaml.safe_load((data_dir / "sites.yaml").read_text(encoding="utf-8")) or {}).get("sites", [])
    _complete_base_urls(sites)
    (config.CONFIG_DIR / "sites.yaml").write_text(yaml.safe_dump(sites, allow_unicode=True), encoding="utf-8")
    employers = data_dir / "employers.yaml"
    source = employers if employers.is_file() else config.PACKAGE_DATA / "employers.yaml"
    (config.CONFIG_DIR / "employers.yaml").write_text(source.read_text(encoding="utf-8"), encoding="utf-8")

    _keep_jobspy_company(jobspy)
    _keep_workday_locations(workday)
    database.init_db()
    db = sqlite3.connect(config.DB_PATH)
    try:
        with db:
            db.execute("CREATE TABLE IF NOT EXISTS intent_agent_location (url TEXT PRIMARY KEY, location TEXT)")
    finally:
        db.close()
    return stage


def _complete_base_urls(sites: dict) -> None:
    """ApplyPilot resolves relative links only for sites listed in its `base_urls`, and its list lacks some
    (SimplyHired): a site missing there uses its search page's domain. Sites it lists as null stay unresolved."""
    base_urls = sites.get("base_urls") or {}
    for site in sites.get("sites") or []:
        name, parts = site.get("name"), urlsplit(site.get("url") or "")
        if name and name not in base_urls and parts.scheme in ("http", "https") and parts.netloc:
            base_urls[name] = f"{parts.scheme}://{parts.netloc}"
    sites["base_urls"] = base_urls


def _keep_jobspy_company(jobspy) -> None:
    """ApplyPilot's JobSpy storage drops the company column; record it beside the row instead."""
    if getattr(jobspy, "_intent_agent_keeps_company", False):
        return
    original = jobspy.store_jobspy_results

    def store_with_company(conn, df, source_label):
        conn.execute("CREATE TABLE IF NOT EXISTS intent_agent_company (url TEXT PRIMARY KEY, company TEXT)")
        for _, row in df.iterrows():
            url, company = str(row.get("job_url", "")), row.get("company")
            if url and url != "nan" and isinstance(company, str) and company:
                conn.execute("INSERT OR IGNORE INTO intent_agent_company (url, company) VALUES (?, ?)", (url, company))
        return original(conn, df, source_label)

    jobspy.store_jobspy_results = store_with_company
    jobspy._intent_agent_keeps_company = True


def _keep_workday_locations(workday) -> None:
    """ApplyPilot reads every Workday posting's detail but stores the search page's location text ("2 Locations",
    or nothing for some employers); record the detail's places beside the row instead (spec 2c item 19)."""
    if getattr(workday.workday_detail, "_intent_agent_keeps_locations", False):
        return
    original = workday.workday_detail

    def detail_keeping_locations(employer, external_path):
        detail = original(employer, external_path)
        info = detail.get("jobPostingInfo", {})
        location = workday_location(info)
        # The link ApplyPilot stores the posting under: the detail's link, or the one its store_results builds.
        url = info.get("externalUrl", "") or f"{employer['base_url']}/{employer['site_id']}{external_path}"
        if location:
            try:
                conn = workday.get_connection()
                conn.execute(
                    "INSERT OR REPLACE INTO intent_agent_location (url, location) VALUES (?, ?)", (url, location)
                )
                conn.commit()
            except sqlite3.Error:  # never cost ApplyPilot the detail it read; the search page's text stays
                pass
        return detail

    detail_keeping_locations._intent_agent_keeps_locations = True
    workday.workday_detail = detail_keeping_locations


def workday_location(info: dict) -> str:
    """A Workday detail's places as written, the primary one first, each once, joined with "; "."""
    places = [info.get("location"), *(info.get("additionalLocations") or [])]
    return "; ".join(dict.fromkeys(p.strip() for p in places if isinstance(p, str) and _value(p)))


def run_sources(data_dir: Path, settings: Settings, sources: list[str], enrich: bool, client=None) -> dict:
    """Run the existing production adapters; unexposed requests are a trace gap."""
    settings.require_external("job discovery", data_dir)
    from .network_dreaming import Journal, observe

    configure(data_dir, settings)
    from .vendor.applypilot import config

    cfg = config.load_search_config()
    if set(sources) - set(LISTING_SOURCES) and not cfg:
        raise InvariantError(f"No searches.yaml in {data_dir}; create it before discovering jobs")
    proxy = os.environ.get(settings.discovery.proxy_env) or None
    reports = {}
    for source in sources:
        prior = Journal(data_dir).context("adapter:" + source, "discovery")
        observe("stage", site="adapter:" + source, operation="discovery", observation="started")
        report = {"error": None, "skipped": None, "stats": None, "prior_experience": prior}
        if source == "smartextract":
            report["failed_sites"] = []
        if source == "jobspy":
            report["query_errors"] = []
        try:
            if source == "jobspy":
                from .vendor.applypilot.discovery import jobspy

                with jobspy_query_errors(jobspy) as report["query_errors"]:
                    report["stats"] = jobspy.run_discovery({**cfg, "proxy": proxy} if proxy else cfg)
            elif source == "workday":
                from .vendor.applypilot.discovery import workday

                workday.setup_proxy(proxy)
                report["stats"] = workday.run_workday_discovery()
            elif source == "simplify_newgrad":
                report["stats"] = _simplify(config.DB_PATH, data_dir, settings, client)
                if report["stats"] is None:
                    report["skipped"] = "disabled in configuration"
            elif source == "smartextract":
                if not llm_configured():
                    report["skipped"] = "no LLM key configured"
                else:
                    from .vendor.applypilot.discovery import smartextract

                    show_window = settings.discovery.show_browser_window
                    with isolated_sites(smartextract) as report["failed_sites"], windowless(smartextract, show_window):
                        report["stats"] = smartextract.run_smart_extract()
        except Exception as error:  # one source's failure must not stop the others
            report["error"] = f"{type(error).__name__}: {error}"
        observe(
            "stage",
            site="adapter:" + source,
            operation="discovery",
            observation="error" if report["error"] else ("missing" if report["skipped"] else "returned"),
        )
        reports[source] = report
    if enrich:
        observe("stage", site="adapter:enrich", operation="discovery", observation="started")
        report = {"error": None, "skipped": None, "stats": None}
        try:
            from .vendor.applypilot.enrichment import detail

            detail.set_proxy(proxy)
            report["retried"] = _retry_missing_text(config.DB_PATH)
            report["stats"] = detail.run_enrichment(limit=settings.discovery.enrich_limit)
        except Exception as error:
            report["error"] = f"{type(error).__name__}: {error}"
        observe(
            "stage",
            site="adapter:enrich",
            operation="discovery",
            observation="error" if report["error"] else "returned",
        )
        reports["enrich"] = report
    return json.loads(json.dumps(reports, default=str))


def _simplify(path: Path, data_dir: Path, settings: Settings, client) -> dict | None:
    from . import simplify_newgrad

    if not settings.discovery.simplify_newgrad.enabled:
        return None
    if client is None:
        with httpx.Client() as owned:
            return _simplify(path, data_dir, settings, owned)
    items = simplify_newgrad.download(settings, data_dir, client)
    kept, dropped = simplify_newgrad.select(
        items, now=datetime.now(UTC), max_age_days=settings.discovery.simplify_newgrad.max_age_days
    )
    return {"downloaded": len(items), "kept": len(kept), "dropped": dict(dropped), **stage(path, kept)}


@contextmanager
def isolated_sites(smartextract):
    """While open, one smartextract site's exception becomes that site's failed result in ApplyPilot's own result
    shape (status SITE_ERROR), so its run goes on with the next site: ApplyPilot reads each page with no guard
    around it. Yields the failed sites (name, link, status, reason), its own *_ERROR results included. Interrupts
    and exits still stop the run. The original function is back when this closes (spec 2c item 19)."""
    original = smartextract._run_one_site
    failed: list[dict] = []

    def run_one_site(name: str, url: str) -> dict:
        try:
            result = original(name, url)
        except Exception as error:  # this site only; the others still run
            result = {"name": name, "status": "SITE_ERROR", "error": _error_line(f"{type(error).__name__}: {error}")}
        if result.get("status") not in _SITE_READ:
            failed.append(
                {"name": name, "url": url, "status": result.get("status"), "error": _error_line(result.get("error"))}
            )
        return result

    smartextract._run_one_site = run_one_site
    try:
        yield failed
    finally:
        smartextract._run_one_site = original


_HTTP_STATUS = re.compile(r"status code (\d{3})|\b(\d{3}) Response\b")
# JobSpy's loggers are named after its scrapers ("JobSpy:ZipRecruiter"); report its own site names ("zip_recruiter"),
# the ones searches.yaml and stored jobs use.
_JOBSPY_SITES = {"ziprecruiter": "zip_recruiter"}


class _JobSpyErrors(logging.Handler):
    """The ERROR records JobSpy logs while one query runs, as (site, HTTP status or None): its loggers do not
    propagate, and with several sites it logs from its own worker threads."""

    def __init__(self):
        super().__init__(logging.ERROR)
        self.seen: list[tuple[str, int | None]] = []

    def emit(self, record):
        found = _HTTP_STATUS.search(record.getMessage())
        status = int(found.group(1) or found.group(2)) if found else None
        site = record.name.split(":", 1)[1].lower()
        self.seen.append((_JOBSPY_SITES.get(site, site), status))


def _query_label(search: dict) -> str:
    """ApplyPilot's own label for one search, as its log lines name it, with the spacing evened out."""
    label = f'"{search["query"]}" in {search["location"]} {"(remote)" if search.get("remote") else ""}'
    if "tier" in search:
        label += f" [tier {search['tier']}]"
    return " ".join(label.split())


@contextmanager
def jobspy_query_errors(jobspy):
    """While open, what JobSpy only logs as an error (a LinkedIn 429, a page with no jobs) is noted for the query it
    happened in: ApplyPilot reads such a query as one that found nothing. Yields one entry per query, site and HTTP
    status (query, site, http_status, rate_limited), never the log text. The original search function, and JobSpy's
    loggers as they were, are back when this closes (spec 2c item 19, issue #1)."""
    original = jobspy._run_one_search
    errors: list[dict] = []

    def run_one_search(search: dict, *args, **kwargs) -> dict:
        handler = _JobSpyErrors()
        loggers = [
            logging.getLogger(name) for name in list(logging.Logger.manager.loggerDict) if name.startswith("JobSpy:")
        ]
        for logger in loggers:
            logger.addHandler(handler)
        try:
            return original(search, *args, **kwargs)
        finally:
            for logger in loggers:
                logger.removeHandler(handler)
            for site, status in dict.fromkeys(handler.seen):
                errors.append(
                    {"query": _query_label(search), "site": site, "http_status": status, "rate_limited": status == 429}
                )

    jobspy._run_one_search = run_one_search
    try:
        yield errors
    finally:
        jobspy._run_one_search = original


@contextmanager
def windowless(smartextract, show_window: bool):
    """While open, smartextract reads a thin page again without a window. It reads each page with Playwright's
    headless shell and, when the cleaned page is under 5000 characters and looks like no CAPTCHA, reads it again in a
    visible Chromium window, which on macOS comes to the front and takes the focus, once for every such page. Here
    that second read starts the same full Chromium in its new headless mode (channel "chromium"): the same browser,
    with no window. First reads, when to read again, the waits and the timeouts stay its own. `show_window`
    (discovery.show_browser_window) keeps its visible window. Its own launcher is back when this closes (decision
    37)."""
    original = smartextract.sync_playwright
    if not show_window:
        smartextract.sync_playwright = lambda: _no_window(original)
    try:
        yield
    finally:
        smartextract.sync_playwright = original


@contextmanager
def _no_window(sync_playwright):
    """One Playwright for smartextract whose Chromium opens no window: a launch asking for one starts the full
    browser in its new headless mode instead; other launches are left as asked."""
    with sync_playwright() as playwright:
        launch = playwright.chromium.launch

        def no_window(**options):
            if options.get("headless") is False:
                options = {**options, "headless": True, "channel": "chromium"}
            return launch(**options)

        playwright.chromium.launch = no_window  # this Playwright only
        yield playwright


def _error_line(text) -> str:
    """An error's first line, kept short: Playwright appends its call log to the message."""
    lines = str(text or "").strip().splitlines()
    return lines[0].strip()[:_ERROR_CHARS] if lines else ""


def _retry_missing_text(path: Path) -> int:
    """Rows ApplyPilot's enrichment finished without real text go back to it, once each. Relative links are
    resolved first, as its enrichment does, so each row is remembered under the link it is retried at."""
    from .vendor.applypilot.enrichment import detail

    db = sqlite3.connect(path)
    try:
        detail.resolve_all_urls(db)
        db.execute("CREATE TABLE IF NOT EXISTS intent_agent_retried (url TEXT PRIMARY KEY)")
        rows = db.execute(
            "SELECT url, site, full_description FROM jobs WHERE detail_scraped_at IS NOT NULL "
            "AND url NOT IN (SELECT url FROM intent_agent_retried)"
        ).fetchall()
        retry = [(url,) for url, site, text in rows if site not in detail.SKIP_DETAIL_SITES and not _value(text)]
        with db:
            db.executemany(
                "UPDATE jobs SET full_description = NULL, detail_scraped_at = NULL, detail_error = NULL WHERE url = ?",
                retry,
            )
            db.executemany("INSERT INTO intent_agent_retried (url) VALUES (?)", retry)
    finally:
        db.close()
    return len(retry)


def _value(raw) -> str:
    """A field from ApplyPilot's DB, empty when its source stored a placeholder for "nothing"."""
    text = "" if raw is None else str(raw)
    return "" if not text.strip() or text.strip().casefold() in _PLACEHOLDERS else text


def external_job_id(url: str) -> str:
    return "job_" + hashlib.sha256(json.dumps(["applypilot", url]).encode()).hexdigest()


def parse_salary(text: str | None) -> Salary | None:
    """ApplyPilot stores JobSpy pay as e.g. "USD150,000-USD200,000/yearly"; keep yearly, monthly, hourly."""
    match = _SALARY.match((text or "").replace(" ", ""))
    if not match or _PERIODS.get(match.group(4) or "") is None:
        return None
    low, high = (float(v.replace(",", "")) if v else None for v in match.group(2, 3))
    currency = match.group(1) if match.group(1) not in (None, "$") else "USD"
    return Salary(currency=currency, period=_PERIODS[match.group(4)], min=low, max=high)


def sync(store: Store, data_dir: Path, settings: Settings) -> dict:
    """Import new postings from ApplyPilot's working DB; refresh text of jobs not yet tagged or shown, and the
    location of jobs not shown, corrected or acted on (Workday's detail lists every place)."""
    settings.require_external("discovery synchronization", data_dir, store.path)
    path = staging_dir(data_dir, settings) / "applypilot.db"
    counts = {"new": 0, "updated": 0, "relocated": 0, "retagged": 0, "relinked": 0, "excluded_titles": 0}
    if not path.is_file():
        return counts
    configure(data_dir, settings)  # the base URLs that links are resolved with
    from .vendor.applypilot import config
    from .vendor.applypilot.enrichment import detail

    excluded = [word.casefold() for word in config.normalize_search_config(_raw_searches(data_dir))["exclude_titles"]]
    db = sqlite3.connect(path)
    db.row_factory = sqlite3.Row
    try:
        tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        companies = (
            {row["url"]: row["company"] for row in db.execute("SELECT url, company FROM intent_agent_company")}
            if "intent_agent_company" in tables
            else {}
        )
        locations = {
            row["url"]: row["location"] for row in db.execute("SELECT url, location FROM intent_agent_location")
        }
        listings = (
            {row["url"]: row for row in db.execute("SELECT url, source, attributes FROM intent_agent_listing")}
            if "intent_agent_listing" in tables
            else {}
        )
        rows = db.execute(
            "SELECT url, title, salary, description, location, site, strategy, full_description, application_url "
            "FROM jobs ORDER BY discovered_at"
        ).fetchall()
    finally:
        db.close()

    counts["relinked"] = _relink(store)
    shown = store.shown_job_ids()
    # Jobs whose location stays as it is (item 18): shown, corrected, or past "pending" on the apply list.
    kept = shown | set(store.tag_overrides())
    kept |= {job_id for job_id, application in store.applications().items() if application["status"] != "pending"}
    for row in rows:
        url = detail.resolve_url(row["url"], row["site"] or "") or row["url"]
        text = _value(row["full_description"]) or _value(row["description"])
        location = _value(locations.get(row["url"])) or _value(row["location"])
        seen = store.external_row(url)
        if seen is None:
            title = _value(row["title"])
            if any(word in title.casefold() for word in excluded):
                store.mark_external(url, None, "excluded")
                counts["excluded_titles"] += 1
                continue
            strategy, listing = row["strategy"] or "", listings.get(row["url"])
            source = "jobspy" if strategy == "jobspy" else "workday" if strategy == "workday_api" else "smartextract"
            source = listing["source"] if listing else source
            company = (
                companies.get(url, "")
                if source in ("jobspy", *LISTING_SOURCES)
                else row["site"]
                if source == "workday"
                else ""
            )
            attributes = {
                **(json.loads(listing["attributes"]) if listing else {}),
                "site": row["site"] or "",
                "strategy": strategy,
                "application_url": _value(row["application_url"]),
            }
            job = Job(
                id=external_job_id(url),
                source=source,
                board=row["site"] or "",
                title=title,
                company=company or "",
                url=url,
                location=location,
                description=text,
                salary=parse_salary(_value(row["salary"])),
                attributes={key: value for key, value in attributes.items() if value},
                tags=[],
            )
            store.add_job(job)
            store.mark_external(url, job.id, "imported")
            counts["new"] += 1
        elif seen["status"] == "imported":
            job = store.job(seen["job_id"])
            stored = _value(job.description)  # a placeholder stored before 2026-10-15 is no text
            tagged = store.is_tagged(job.id)
            if text and text != stored and job.id not in shown and not (tagged and stored):
                if tagged:  # it was tagged without its text: tag it again from the text
                    store.untag(job.id)
                    counts["retagged"] += 1
                stored = text
            if stored != job.description:
                store.add_job(store.job(job.id).model_copy(update={"description": stored}))
                counts["updated"] += 1
            if location and location != job.location and job.id not in kept:
                counts["retagged"] += _relocate(store, job.id, location)
                counts["relocated"] += 1
    return counts


def _relocate(store: Store, job_id: str, location: str) -> bool:
    """Give a stored job the location just read (item 18). A tagged job swaps its location tags for the pre-tags
    when every place is read, and otherwise goes back to tagging (returns True). Being tagged is kept as it was, so
    the swap uses no tagging budget."""
    job, requeued = store.job(job_id), False
    if store.is_tagged(job_id):
        places = read_locations(location, store.vocabulary())
        if places is None:
            job, requeued = store.untag(job_id), True
        else:
            job = job.model_copy(update={"tags": [t for t in job.tags if not t.startswith("location.")] + places})
    store.add_job(job.model_copy(update={"location": location}))
    return requeued


def _relink(store: Store) -> int:
    """Jobs stored with a relative link (before 2026-10-15) get the full link, keeping their id, tags and apply
    status; the full link is recorded too, so ApplyPilot rewriting its row later finds the same job."""
    from .vendor.applypilot.enrichment import detail

    relinked = 0
    for external in store.external_rows():
        url, job_id = external["url"], external["job_id"]
        if external["status"] != "imported" or url.startswith(("http://", "https://")):
            continue
        job = store.job(job_id)
        full = detail.resolve_url(url, job.board)
        if full and full != url and store.external_row(full) is None:
            store.add_job(job.model_copy(update={"url": full}))
            store.mark_external(full, job_id, "imported")
            relinked += 1
    return relinked


def _raw_searches(data_dir: Path) -> dict:
    path = Path(data_dir) / "searches.yaml"
    if not path.is_file():
        return {}
    return yaml.safe_load(path.read_text(encoding="utf-8")) or {}
