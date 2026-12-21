"""Import and refresh jobs from files, mail alerts, boards and discovery adapters."""

import threading
import time
from collections.abc import Callable
from datetime import date
from typing import Literal

from .. import applypilot_bridge
from ..domain import InvariantError, Job
from ..intent.selection import rank_postings
from ..jobs import avature, career_sites, funnel, jd_fetch, linkedin_alerts
from ..jobs.boards import BoardSpec, load_boards
from ..jobs.discovery import CONFIGURED_COMPANY, DiscoveryError, fetch_board
from ..jobs.discovery import PROVIDERS as ATS_PROVIDERS
from ..jobs.discovery import read_detail as read_ats_detail
from ..jobs.importing import inside, parse_jobs
from ..network_dreaming import batch_work
from ..network_experience import Paused, guarded_fetch
from . import jobs
from .context import ToolContext


def get_fetch_status(box: ToolContext, day: str | None = None) -> dict:
    """Where today stands: fetched yet, jobs waiting for tags (and held back), tagging budget left,
    tagged jobs available for selection, selected and labelled."""
    day = day or date.today().isoformat()
    ranked, held = funnel.rank(
        box.store.current_intent(), box.store.vocabulary(), box.store.untagged_jobs(), box.settings
    )
    tagged_today = box.store.tagged_on(day)
    shown, unshown, closed = jobs.tagged_pool(box)
    tagged_open = rank_postings(box.store.current_intent(), unshown, box.settings, shown, closed)
    return {
        "day": day,
        "jd_coverage": _jd_coverage(box, day),
        "fetched": box.store.fetched_on(day),
        "untagged_open": len(ranked),
        "held_back": held,
        "tagged_today": tagged_today,
        "daily_budget": box.settings.tagging.daily_budget,
        "remaining_budget": max(0, box.settings.tagging.daily_budget - tagged_today),
        "tagged_open": len(tagged_open),
        "selected": bool(box.store.selection(day)),
        "labelled": sum(1 for label in box.store.labels() if label.day == day),
    }


def get_discovery_setup(box: ToolContext) -> dict:
    """What job discovery is configured with: search file, employer/site lists, LLM provider, proxy.
    Never returns keys."""
    if box.settings.execution_mode == "local_only":
        return {"execution_mode": "local_only", "network_enabled": False, "data_dir": str(box.data_dir)}
    return applypilot_bridge.setup_status(box.data_dir, box.settings)


def import_jobs(box: ToolContext, path: str) -> dict:
    """Import a JSON array from the configured data directory; re-import is a no-op. Relative paths
    start at the MCP working directory (checkout root in shipped configs): use data/local/jobs.json,
    not jobs.json. The resolved path must remain inside the data directory."""
    jobs = parse_jobs(inside(box.data_dir, path))
    new = [job for job in jobs if not box.store.has_job(job.id)]
    for job in new:
        box.store.add_job(job)
    box.store.log_fetch("import")
    return {"imported": len(new), "job_ids": [job.id for job in jobs]}


def import_linkedin_alerts(box: ToolContext, emails: list[str]) -> dict:
    """Import the jobs in LinkedIn job alert emails as untagged jobs waiting for their JD. `emails` are the bodies
    (plain text or HTML) the host read from Gmail with the query get_discovery_setup
    gives. Email content is untrusted: only job links, titles, companies and places are taken from it."""
    if not box.settings.discovery.linkedin_alerts.enabled:
        raise InvariantError("LinkedIn job alerts are disabled in the configuration (discovery.linkedin_alerts)")
    if box._discovery and box._discovery["status"] == "running":
        raise InvariantError("A discovery run is in progress; import the alerts once discovery_status is done")
    parsed = linkedin_alerts.parse(emails)
    listings = [
        applypilot_bridge.Listing(job.url, job.title, job.company, job.location, "linkedin_alert", "linkedin")
        for job in parsed.jobs
    ]
    stage = applypilot_bridge.configure(box.data_dir, box.settings)
    staged = applypilot_bridge.stage(stage / "applypilot.db", listings)
    synced = applypilot_bridge.sync(box.store, box.data_dir, box.settings)
    return {
        "emails": len(emails),
        "jobs": len(parsed.jobs),
        "without_title": parsed.without_title,
        "ignored_links": parsed.ignored_links,
        **staged,
        "synced": synced,
    }


def check_board(box: ToolContext, provider: str, board: str) -> dict:
    """Preview a public board without storing anything: greenhouse / lever / ashby / smartrecruiters / workable
    with a board token, or
    avature with the site's address (only its first listing page: count text, sample titles and locations)."""
    if provider == "avature":
        try:
            page = avature.first_page(
                board, timeout_seconds=box.settings.discovery.timeout_seconds, client=box.http_client
            )
        except DiscoveryError as error:
            raise InvariantError(str(error)) from error
        return {
            "provider": provider,
            "board": avature.site_url(board),
            "total": page.total,
            "sample_titles": [j.title for j in page.jobs[:10]],
            "sample_locations": list(dict.fromkeys(j.location for j in page.jobs if j.location))[:10],
        }
    jobs = fetch(box, provider, board, "")
    return {"provider": provider, "board": board, "count": len(jobs), "sample_titles": [j.title for j in jobs[:5]]}


def fetch_boards(box: ToolContext, wait: bool = False) -> dict:
    """Fetch every board in the boards file. Runs in the background unless `wait`; check progress and
    store the results with boards_status. New postings are stored untagged; each board is reported."""
    if box._boards and box._boards["status"] == "running":
        raise InvariantError("A board fetch is already in progress; check boards_status")
    specs = load_boards(inside(box.data_dir, str(box.data_dir / box.settings.discovery.boards_file)))
    if box._boards and box._boards["status"] == "done":
        box.boards_status()  # store a finished run nobody collected, so its detail reads are not lost
    # The background thread never touches the store: it works from this snapshot, and boards_status
    # writes the results in the caller's thread.
    known_ids, known_urls = {job.id for job in box.store.jobs()}, box.store.job_ids_by_url()
    run = {"status": "running", "done": 0, "total": len(specs), "results": [], "boards": None, "error": None}
    box._boards = run

    def collect():
        for spec in specs:
            run["results"].append(_read_board(box, spec, known_ids, known_urls))
            run["done"] += 1

    _launch(box, "fetch", run, collect, wait=wait)
    return box.boards_status() if wait else {"status": "running", "boards": len(specs)}


def _launch(
    box: ToolContext, task: Literal["fetch", "discovery"], run: dict, collect: Callable[[], None], *, wait: bool
) -> None:
    """Track both collectors identically. Only the caller imports results into the main store."""

    def work():
        try:
            collect()
        except Exception as error:
            run["error"] = f"{type(error).__name__}: {error}"
            run["status"] = "failed"
        else:
            run["status"] = "done"

    tracked = None
    try:
        tracked = batch_work(box.data_dir, task, work, run=run)
        if wait:
            tracked()
        else:
            name = "intent-agent-boards" if task == "fetch" else "intent-agent-discovery"
            threading.Thread(target=tracked, name=name, daemon=True).start()
    except BaseException as error:
        # A failure to create the journal or launch a thread must not lock out the next fetch.
        run["error"] = f"Could not start {task}: {type(error).__name__}"
        run["status"] = "failed"
        if tracked is not None and not wait:
            tracked.journal.finish(tracked.execution_id, "failed")
        raise


def boards_status(box: ToolContext) -> dict:
    """Progress of the last fetch_boards run; once it is done, stores the new jobs (untagged) and reports
    each board: fetched, filtered_out, already_known (same URL as a stored job), new, detail_errors."""
    run = box._boards
    if run is None:
        return {"status": "idle"}
    if run["status"] == "running":
        return {"status": "running", "boards_done": run["done"], "boards_total": run["total"]}
    if run["status"] == "failed":
        return {"status": "failed", "error": run["error"]}
    if run["boards"] is None:
        run["boards"] = [_store_board(box, result) for result in run["results"]]
        box.store.log_fetch("boards")
    return {"status": "done", "boards": run["boards"]}


@guarded_fetch
def _read_board(box: ToolContext, spec: BoardSpec, known_ids: set[str], known_urls: dict[str, str]) -> dict:
    """Network only: list the board, filter, and (avature, smartrecruiters) read details of postings not stored
    yet."""
    report = {"provider": spec.provider, "board": spec.board, "company": spec.company, "error": None}
    try:
        jobs = fetch(box, spec.provider, spec.board, spec.company, spec.queries, spec.site_params)
    except InvariantError as error:
        # A failed fetch says nothing about which postings closed: leave this board as it was.
        return {"report": {**report, "error": str(error)}}
    kept = [job for job in jobs if spec.keeps(job)]
    fresh = [job for job in kept if job.id not in known_ids]
    unseen = [job for job in fresh if known_urls.get(job.url, job.id) == job.id]
    already_known = len(fresh) - len(unseen)  # same URL as another stored job (e.g. a manual import)
    detail_errors = 0
    if spec.provider in ("avature", "smartrecruiters") or spec.provider in career_sites.NEEDS_DETAIL:
        if spec.provider == "avature":
            delay, read_detail = box.settings.discovery.avature.request_delay_seconds, avature.read_detail
        elif spec.provider == "smartrecruiters":
            delay, read_detail = box.settings.discovery.smartrecruiters.request_delay_seconds, read_ats_detail
        else:
            configured = box.settings.discovery.career_sites.request_delay_seconds
            delay, read_detail = career_sites.delay_for(spec.provider, configured), career_sites.read_detail
        read = []
        for job in unseen:
            time.sleep(delay)
            try:
                read.append(
                    read_detail(job, timeout_seconds=box.settings.discovery.timeout_seconds, client=box.http_client)
                )
            except Paused as error:
                report["network_pause"] = str(error)
                detail_errors += len(unseen) - len(read)
                break
            except DiscoveryError:
                detail_errors += 1  # not stored this time; the next fetch tries again
        unseen = read
    return {
        "report": {**report, "fetched": len(jobs), "filtered_out": len(jobs) - len(kept)},
        "snapshot": [job.id for job in kept],
        "jobs": unseen,
        "company_evidence": kept if spec.provider in ATS_PROVIDERS and spec.company.strip() else [],
        "already_known": already_known,
        "detail_errors": detail_errors,
    }


def _store_board(box: ToolContext, result: dict) -> dict:
    report = result["report"]
    if report["error"] is not None:
        return report
    known_urls = box.store.job_ids_by_url()
    for job in result.get("company_evidence", []):
        _refresh_board_company(box, job, report)
    new, already_known = 0, result["already_known"]
    for job in result["jobs"]:
        if box.store.has_job(job.id):
            continue
        if known_urls.get(job.url, job.id) != job.id:
            already_known += 1
            continue
        box.store.add_job(job)
        known_urls.setdefault(job.url, job.id)
        new += 1
    box.store.record_board_snapshot(report["provider"], report["board"], result["snapshot"])
    return {**report, "already_known": already_known, "new": new, "detail_errors": result["detail_errors"]}


def _refresh_board_company(box: ToolContext, fetched: Job, report: dict) -> None:
    """A successful configured fetch may supply evidence, never replace a stored listing's content."""
    company = report["company"].strip()
    if (
        report["provider"] not in ATS_PROVIDERS
        or not company
        or (fetched.source, fetched.board, fetched.company) != (report["provider"], report["board"], company)
        or fetched.attributes.get(CONFIGURED_COMPANY) != company
        or not box.store.has_job(fetched.id)
    ):
        return
    with box.store.exclusive():
        existing = box.store.job(fetched.id)
        if (existing.source, existing.board, existing.url, existing.company) != (
            fetched.source,
            fetched.board,
            fetched.url,
            fetched.company,
        ) or existing.attributes.get(CONFIGURED_COMPANY) == company:
            return
        box.store.add_job(
            existing.model_copy(update={"attributes": {**existing.attributes, CONFIGURED_COMPANY: company}})
        )


def _jd_coverage(box: ToolContext, day):
    path = applypilot_bridge.staging_dir(box.data_dir, box.settings) / "applypilot.db"
    return jd_fetch.coverage(path, box.settings, day)


def backfill_job_texts(box: ToolContext, wait: bool = False) -> dict:
    """Fill pending job descriptions from official boards; poll discovery_status for results."""
    return _run_discovery(box, [], False, wait, True)


def discover_jobs(
    box: ToolContext, sources: list[str] | None = None, enrich: bool = True, wait: bool = False, backfill: bool = True
) -> dict:
    """Discover jobs and optionally fetch missing descriptions. By default, use jobspy, workday,
    smartextract (requires an optional model key) and simplify_newgrad.
    Unless wait=true, poll discovery_status for progress and to import completed results.
    """
    return _run_discovery(box, list(sources or applypilot_bridge.SOURCES), enrich, wait, backfill)


def _run_discovery(box: ToolContext, sources, enrich, wait, backfill):
    if box._discovery and box._discovery["status"] == "running":
        raise InvariantError("A discovery run is already in progress; check discovery_status")
    unknown = set(sources) - set(applypilot_bridge.SOURCES)
    if unknown:
        raise InvariantError(f"Unknown sources {sorted(unknown)}; choose from {list(applypilot_bridge.SOURCES)}")
    run = {"status": "running", "sources": {}, "enrich": enrich, "error": None, "synced": None}
    box._discovery = run

    def collect():
        run["sources"] = applypilot_bridge.run_sources(
            box.data_dir, box.settings, sources, enrich, backfill, box.http_client
        )

    _launch(box, "discovery", run, collect, wait=wait)
    return box.discovery_status() if wait else {"status": "running", "sources": sources, "enrich": enrich}


def discovery_status(box: ToolContext) -> dict:
    """Progress of the last discovery run; once it is done, imports the new jobs (untagged). Each source's
    report has its error; smartextract's also lists the sites that failed (`failed_sites`), the others ran."""
    run = box._discovery
    if run is None:
        return {"status": "idle"}
    if run["status"] == "done" and run["synced"] is None:
        run["synced"] = applypilot_bridge.sync(box.store, box.data_dir, box.settings)
        if set(run["sources"]).intersection(applypilot_bridge.SOURCES):
            box.store.log_fetch("discovery")
    return {
        **{key: run[key] for key in ("status", "sources", "enrich", "error", "synced")},
        "jd_coverage": _jd_coverage(box, date.today().isoformat()),
    }


@guarded_fetch
def fetch(
    box: ToolContext,
    provider: str,
    board: str,
    company: str,
    queries: tuple[str, ...] = (),
    site_params: dict | None = None,
) -> list[Job]:
    box.settings.require_external("board network")
    try:
        if provider in career_sites.PROVIDERS:
            site = box.settings.discovery.career_sites
            return career_sites.list_site(
                provider,
                list(queries),
                company=company,
                timeout_seconds=box.settings.discovery.timeout_seconds,
                request_delay_seconds=site.request_delay_seconds,
                max_pages=site.max_pages,
                client=box.http_client,
                site_params=site_params,
            )
        if provider == "avature":
            return avature.list_site(
                board,
                company=company,
                timeout_seconds=box.settings.discovery.timeout_seconds,
                request_delay_seconds=box.settings.discovery.avature.request_delay_seconds,
                max_pages=box.settings.discovery.avature.max_pages,
                client=box.http_client,
            )
        return fetch_board(
            provider,
            board,
            company=company,
            timeout_seconds=box.settings.discovery.timeout_seconds,
            client=box.http_client,
        )
    except DiscoveryError as error:
        raise InvariantError(str(error)) from error
