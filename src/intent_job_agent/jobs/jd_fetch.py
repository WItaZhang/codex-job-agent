"""Job description provenance in ApplyPilot's staging database."""

import json
import random
import re
import sqlite3
import time
from collections import Counter, defaultdict
from contextlib import closing, contextmanager
from datetime import date, timedelta
from statistics import median
from threading import Lock
from unittest.mock import patch
from urllib.parse import urljoin, urlsplit

import httpx
import yaml
from bs4 import BeautifulSoup

from ..applypilot_bridge import LISTING_SOURCES, _value, workday_location
from ..network_experience import Guard, Paused
from .big_company_track import _Employer
from .discovery import PROVIDERS, DiscoveryError, fetch_board, html_to_text
from .pretag import _locations, _region


def schema(db):
    db.execute("CREATE TABLE IF NOT EXISTS intent_agent_jd(url TEXT PRIMARY KEY, status TEXT, detail TEXT)")


def metadata(db):
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='intent_agent_jd'").fetchone():
        return {
            url: (status, detail) for url, status, detail in db.execute("SELECT url,status,detail FROM intent_agent_jd")
        }
    return {}


def state(row, records):
    status, detail = records.get(row["url"], (None, None))
    if _value(row["full_description"]) or _value(row["description"]):
        return ("official", detail) if status == "official" else ("present", None)
    if status == "pending" or (row["site"] or "").casefold() == "linkedin":
        return "pending", detail or "unrecorded"
    return "none", None


def _details(path, status):
    with closing(sqlite3.connect(path)) as db:
        db.row_factory = sqlite3.Row
        records = metadata(db)
        result = {u: d for u, (s, d) in records.items() if s == status}
        for row in db.execute("SELECT * FROM jobs"):
            s, d = state(row, records)
            if s == status:
                result[row["url"]] = d
            else:
                result.pop(row["url"], None)
        return result


def pending_reasons(path):
    return _details(path, "pending")


def official_sources(path):
    return _details(path, "official")


def failure(response):
    target = response.headers.get("Location", "") if 300 <= response.status_code < 400 else ""
    path = urlsplit(urljoin(response.url, target)).path
    if response.status_code in (429, 999):
        return "rate_limited"
    if path.startswith(("/login", "/authwall", "/signup", "/uas/")):
        return "authwall"
    if path.startswith("/checkpoint"):
        return "captcha"
    if "captcha" in response.text.casefold() and not (
        response.status_code == 200
        and path.startswith("/jobs/view/")
        and BeautifulSoup(response.text, "html.parser").find(class_="show-more-less-html__markup") is not None
    ):
        return "captcha"
    if target:
        return "redirect"
    if response.status_code != 200:
        return f"http_{response.status_code}"
    if not path.startswith("/jobs/view/"):
        return "redirect"
    return None


class DetailGate:
    def __init__(self):
        self.counts = dict(requested=0, with_text=0, skipped_known=0, pending=0)
        self.blocked = None

    def report(self):
        return {**self.counts, "blocked": self.blocked}


@contextmanager
def paced_linkedin(path, settings, *, sleep=time.sleep, uniform=random.uniform):
    from jobspy.linkedin import LinkedIn

    original = LinkedIn._fetch_details
    gate = DetailGate()
    lock = Lock()
    cfg = settings.discovery.linkedin_detail
    with closing(sqlite3.connect(path, check_same_thread=False)) as db:
        schema(db)
        known = {
            u
            for u, a, b in db.execute("SELECT url,description,full_description FROM jobs WHERE site = 'linkedin'")
            if _value(a) or _value(b)
        }

        def fetch(scraper, job_id):
            url = f"{scraper.base_url}/jobs/view/{job_id}"
            with lock, db:
                if url in known:
                    gate.counts["skipped_known"] += 1
                    return {}
                reason = "skipped_after_block"
                if not gate.blocked:
                    get = scraper.session.get
                    reason = "error"

                    def request(url, **kwargs):
                        if gate.counts["requested"]:
                            sleep(uniform(cfg.delay_seconds, cfg.delay_seconds + cfg.jitter_seconds))
                        gate.counts["requested"] += 1
                        return get(url, **kwargs, timeout=settings.discovery.timeout_seconds, allow_redirects=False)

                    def observed(url, **kwargs):
                        nonlocal reason
                        response = request(url, **kwargs)
                        reason = failure(response)
                        if reason == "redirect" and response.status_code in (301, 302, 303, 307, 308):
                            target = urljoin(url, response.headers.get("Location", ""))
                            parsed = urlsplit(target)
                            host = parsed.hostname or ""
                            if (
                                response.headers.get("Location")
                                and parsed.scheme == "https"
                                and parsed.username is None
                                and parsed.password is None
                                and (host == "linkedin.com" or host.endswith(".linkedin.com"))
                                and parsed.path.startswith("/jobs/view/")
                            ):
                                reason = "error"
                                response = request(target, **kwargs)
                                reason = failure(response)
                        return response

                    with patch.object(scraper.session, "get", observed):
                        try:
                            details = original(scraper, job_id)
                        except Exception:
                            details = {}
                            reason = reason or "error"
                    if not reason and _value(details.get("description")):
                        known.add(url)
                        gate.counts["with_text"] += 1
                        db.execute(
                            "UPDATE jobs SET full_description=?,detail_scraped_at=CURRENT_TIMESTAMP WHERE url=?",
                            (details["description"], url),
                        )
                        db.execute("DELETE FROM intent_agent_jd WHERE url=?", (url,))
                        return details
                    reason = reason or "empty_page"
                    if reason in {"rate_limited", "captcha", "authwall"}:
                        gate.blocked = {"reason": reason, "request": gate.counts["requested"]}
                gate.counts["pending"] += 1
                db.execute("INSERT OR REPLACE INTO intent_agent_jd VALUES (?, 'pending', ?)", (url, reason))
                return {}

        with patch.object(LinkedIn, "_fetch_details", fetch):
            yield gate


def coverage(path, settings, day):
    report = {"day": day, "sources": {}, "warnings": []}
    if not path.is_file():
        return report
    cfg = settings.discovery.jd_coverage
    start = (date.fromisoformat(day) - timedelta(days=cfg.history_days)).isoformat()
    counts = defaultdict(lambda: defaultdict(Counter))
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        records = metadata(db)
        for row in db.execute(
            "SELECT *,date(discovered_at,'localtime') AS day FROM jobs "
            "WHERE date(discovered_at,'localtime') BETWEEN ? AND ?",
            (start, day),
        ):
            source = (
                row["site"]
                if row["strategy"] == "jobspy"
                else row["strategy"]
                if row["strategy"] in LISTING_SOURCES
                else ("workday" if row["strategy"] == "workday_api" else "smartextract")
            )
            bucket = counts[source][row["day"]]
            bucket["new"] += 1
            status = state(row, records)[0]
            bucket["with_jd" if status == "present" else status] += 1
    for source, days in counts.items():
        recent = [v["with_jd"] / v["new"] for d, v in days.items() if d != day and v["new"] >= cfg.min_new]
        baseline = median(recent) if recent else None
        current = days[day]
        report["sources"][source] = {k: current[k] for k in ("new", "with_jd", "official", "pending", "none")}
        n = current["new"]
        ratio = current["with_jd"] / n if n else None
        kind = None
        if not n:
            kind = "no_new"
        elif not ratio:
            kind = "zero"
        elif n >= cfg.min_new and baseline and ratio < baseline * cfg.drop_ratio:
            kind = "drop"
        if kind and source not in LISTING_SOURCES:  # lists never carry text
            report["warnings"].append(dict(source=source, kind=kind, ratio=ratio, recent_ratio=baseline))
    return report


def same_title(a, b):
    def tokens(title):
        return re.findall(r"[^\W_]+|[+#]", (title or "").casefold().replace("&", " and "))

    return bool(tokens(a)) and tokens(a) == tokens(b)


def words(value):
    return " ".join(re.findall(r"[^\W_]+", value.casefold().replace("&", " and ")))


def places_fit(left, right):
    if not left.strip() or not right.strip():
        return False
    if ";" in right:
        return any(places_fit(left, part) for part in right.split(";"))
    refs, _, _ = _locations(left)
    targets, mode, _ = _locations(right)
    if refs and targets:
        countries = {ref.split(".")[1] for ref in refs}
        if countries.isdisjoint(ref.split(".")[1] for ref in targets):
            return False
        for country in countries:

            def regions(text, country):
                return {region for part in text.split(",")[1:] if (region := _region(country, part.strip()))}

            a, b = regions(left, country), regions(right, country)
            if a and b and a.isdisjoint(b):
                return False
    if set(refs) & set(targets):
        return True
    if refs == ["location.us"]:
        return mode == "remote" and (not targets and words(right) == "remote" or "location.us" in targets)
    cities = [ref.split(".")[2].replace("_", " ") for ref in refs if ref.count(".") == 2]
    if not refs:
        city = re.sub(r"\b(greater|metropolitan|bay|area|city)\b", "", left.split(",")[0], flags=re.I)
        cities = [words(city)]
    return any(city and f" {city} " in f" {words(right)} " for city in cities)


def company_key(name):
    return re.sub(r"(?:\s+(?:inc|llc|ltd|corp|corporation|co))+$", "", words(name))


def configured(data_dir, settings):
    def read(name):
        path = data_dir / name
        if not path.is_file():
            return {}
        return yaml.safe_load(path.read_text()) or {}

    big = read(settings.big_companies.config_file)
    boards = {}
    employers = (
        read("employers.yaml")
        if (data_dir / "employers.yaml").exists()
        else read(settings.discovery.applypilot_dir + "/config/employers.yaml")
    )
    for group in [employers, big.get("workday") or {}]:
        for entry in group.get("employers", {}).values():
            if entry.get("name"):
                boards[company_key(entry["name"])] = {**entry, "provider": "workday"}
    for group in [big, read(settings.discovery.boards_file)]:
        for entry in group.get("boards", []):
            if entry.get("company") and entry.get("provider") in PROVIDERS:
                boards[company_key(entry["company"])] = entry
    for name, entry in read(settings.discovery.jd_backfill.boards_file).get("companies", {}).items():
        boards[company_key(name)] = entry
    return boards


class RequestLimit(Exception):
    pass


class BoardClient:
    def __init__(self, client, cfg, sleep, guard):
        self.client, self.cfg, self.sleep, self.guard = client, cfg, sleep, guard
        self.requests = 0
        self.stopped = set()

    def request(self, method, url, **kwargs):
        host = urlsplit(url).hostname
        if host in self.stopped:
            raise RequestLimit(host)
        if self.requests >= self.cfg.max_requests:
            self.stopped.add("max_requests")
            raise RequestLimit("max_requests")
        if self.requests:
            self.sleep(self.cfg.request_delay_seconds)
        attempt = self.guard.begin(url, "fetch")
        self.requests += 1
        try:
            response = self.client.request(method, url, **kwargs)
        except Exception:
            self.guard.finish(attempt, "transient")
            raise
        status = response.status_code
        if status == 429:
            self.stopped.add(host)
        result = "rate_limit" if status == 429 else ("transient" if status >= 500 else "success")
        self.guard.finish(attempt, result, retry_after=response.headers.get("Retry-After"))
        return response

    def get(self, url, **kwargs):
        return self.request("GET", url, **kwargs)


def workday_matches(board, row, client, timeout, cache):
    employer = _Employer.model_validate(
        {k: board[k] for k in ("tenant", "site_id", "base_url")} | {"name": row["company"]}
    )
    api = f"{employer.base_url}/wday/cxs/{employer.tenant}/{employer.site_id}"
    key = (api, row["title"])
    if key not in cache:
        items = []
        total = None
        while total is None or len(items) < total:
            response = client.request(
                "POST",
                api + "/jobs",
                json={"searchText": row["title"], "appliedFacets": {}, "offset": len(items), "limit": 20},
                timeout=timeout,
                follow_redirects=False,
            )
            response.raise_for_status()
            body = response.json()
            if total is None:
                total = int(body["total"])
            page = body["jobPostings"]
            if not page and len(items) < total:
                raise ValueError("Incomplete Workday search")
            items.extend(page)
        cache[key] = items
    matches = [
        item
        for item in cache[key]
        if same_title(row["title"], item["title"])
        and places_fit(row["location"] or "", item.get("locationsText") or "")
    ]
    if len(matches) != 1:
        return "ambiguous" if matches else "no_match", None
    path = matches[0]["externalPath"]
    if not path.startswith("/job/"):
        raise ValueError("Invalid Workday path")
    if (api, path) not in cache:
        response = client.get(api + path, timeout=timeout, follow_redirects=False)
        response.raise_for_status()
        cache[api, path] = response.json()["jobPostingInfo"]
    info = cache[api, path]
    if not same_title(row["title"], info["title"]) or not places_fit(row["location"], workday_location(info)):
        return "no_match", None
    return None, (html_to_text(info.get("jobDescription") or ""), f"{employer.base_url}/{employer.site_id}{path}")


def backfill(path, data_dir, settings, *, client=None, sleep=time.sleep, today=None):
    settings.require_external("official JD backfill", data_dir)
    if client is None:
        with httpx.Client() as owned:
            return backfill(path, data_dir, settings, client=owned, sleep=sleep, today=today)
    cfg = settings.discovery.jd_backfill
    today = today or date.today()
    net = BoardClient(client, cfg, sleep, Guard.local(data_dir))
    mapping = configured(data_dir, settings)
    listings, resolved, workday = {}, {}, {}
    reasons, boards = Counter(), Counter()
    attempted = filled = 0
    with closing(sqlite3.connect(path)) as db:
        db.row_factory = sqlite3.Row
        schema(db)
        db.execute(
            "CREATE TABLE IF NOT EXISTS intent_agent_jd_boards(company TEXT PRIMARY KEY, board TEXT, checked TEXT)"
        )
        records = metadata(db)
        has_company = db.execute("SELECT 1 FROM sqlite_master WHERE name='intent_agent_company'").fetchone()
        company = "(SELECT company FROM intent_agent_company c WHERE c.url=j.url)" if has_company else "NULL"
        rows = [
            r
            for r in db.execute(
                f"SELECT j.*, {company} AS company FROM jobs j WHERE date(discovered_at,'localtime')>=?",
                ((today - timedelta(days=cfg.max_age_days)).isoformat(),),
            )
            if state(r, records)[0] == "pending"
        ]

        def load(board, company):
            key = board["provider"], board["board"]
            if key not in listings:
                try:
                    listings[key] = fetch_board(
                        *key, company=company, timeout_seconds=settings.discovery.timeout_seconds, client=net
                    )
                except DiscoveryError as exc:
                    cause = exc.__cause__
                    if isinstance(cause, httpx.HTTPStatusError) and cause.response.status_code in (404, 410):
                        listings[key] = None
                    else:
                        raise
            return listings[key]

        def resolve(key, company):
            if key in mapping:
                return mapping[key], None
            saved = db.execute("SELECT board,checked FROM intent_agent_jd_boards WHERE company=?", (key,)).fetchone()
            if saved:
                age = (today - date.fromisoformat(saved["checked"])).days
                if saved["board"] and age < cfg.found_retry_days:
                    cached = json.loads(saved["board"])
                    if load(cached, company):
                        return cached, None
                elif not saved["board"] and age < cfg.miss_retry_days:
                    boards["cached_missing"] += 1
                    return None, "no_board"
            for slug in dict.fromkeys((key.replace(" ", ""), key.replace(" ", "-"))):
                for provider in ("greenhouse", "ashby", "lever"):
                    candidate = dict(provider=provider, board=slug)
                    if load(candidate, company):
                        db.execute(
                            "INSERT OR REPLACE INTO intent_agent_jd_boards VALUES(?,?,?)",
                            (key, json.dumps(candidate), today.isoformat()),
                        )
                        boards["found"] += 1
                        return candidate, None
            db.execute("INSERT OR REPLACE INTO intent_agent_jd_boards VALUES(?,NULL,?)", (key, today.isoformat()))
            boards["missing"] += 1
            return None, "no_board"

        for row in rows:
            key = company_key(row["company"] or "")
            if not key:
                reasons["no_company"] += 1
                continue
            attempted += 1
            try:
                if key not in resolved:
                    resolved[key] = resolve(key, row["company"])
                board, reason = resolved[key]
                match = None
                if board and board["provider"] == "workday":
                    reason, match = workday_matches(board, row, net, settings.discovery.timeout_seconds, workday)
                elif board:
                    jobs = load(board, row["company"]) or []
                    matches = [
                        j
                        for j in jobs
                        if same_title(j.title, row["title"] or "") and places_fit(row["location"] or "", j.location)
                    ]
                    if len(matches) == 1:
                        match = matches[0].description, matches[0].url
                    else:
                        reason = "ambiguous" if matches else "no_match"
                with db:
                    if match and _value(match[0]):
                        db.execute(
                            "UPDATE jobs SET full_description=?,detail_scraped_at=CURRENT_TIMESTAMP WHERE url=?",
                            (match[0], row["url"]),
                        )
                        db.execute(
                            "INSERT OR REPLACE INTO intent_agent_jd VALUES(?,'official',?)", (row["url"], match[1])
                        )
                        filled += 1
                    else:
                        reasons[reason or "empty_page"] += 1
            except (DiscoveryError, Paused, RequestLimit, httpx.HTTPError, ValueError, KeyError) as exc:
                reason = str(exc) if isinstance(exc, RequestLimit) else "board_error"
                resolved[key] = None, reason
                reasons[reason] += 1
    return dict(
        pending=len(rows),
        attempted=attempted,
        filled=filled,
        still_pending=len(rows) - filled,
        by_reason=dict(reasons),
        boards=dict(boards),
        requests=net.requests,
        stopped=sorted(net.stopped),
    )
