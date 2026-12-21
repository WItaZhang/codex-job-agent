"""Synthetic form snapshots and the browser used by the checkpoint service."""

import json
import time
from pathlib import Path

from intent_job_agent.form_fill.checkpoint import Config
from intent_job_agent.form_fill.recording import Capture
from tests.apply.fakes import synthetic_binding

URL = "https://jobs.example.test/acme/apply"


def control(order, question, value="", section="", required=False, kind="text"):
    return {
        "order": order,
        "tag": "input",
        "type": kind,
        "role": "",
        "id": f"c{order}",
        "name": f"c{order}",
        "labels": {"label_for": question},
        "value": value,
        "options": [],
        "required": required,
        "section": section,
    }


def raw(*controls, url=URL, heading="My Information", step=""):
    frame = {
        "url": url,
        "scope": "page",
        "controls": list(controls),
        "pairs": [],
        "actions": ["Next"],
        "notices": [heading],
        "step": step,
        "headings": [heading] if heading else [],
    }
    return {"url": url, "frames": [frame]}


INFO = raw(control(1, "First Name", required=True), control(2, "Email"))


class FakeBrowser:
    """The applying Chrome as the service sees it: tabs (with their openers), what each tab shows now, and the
    requests made since the last drain. T0 is the user's mail tab, open before the run."""

    def __init__(self):
        self.list = [{"id": "T0", "type": "page", "url": "https://mail.example.org/inbox", "openerId": None}]
        self.pages: dict[str, dict] = {"T0": raw(control(1, "Search mail"), url="https://mail.example.org/inbox")}
        self.requests: list[dict] = []
        self.finished: list[dict] = []
        self.seq = 0
        self.reads: list[str] = []
        self.hidden: list = []
        self.delay = 0.0
        self.broken: set[str] = set()

    def show(self, tab: str, page: dict, opener: str | None = None) -> None:
        if tab not in self.pages:
            self.list.append({"id": tab, "type": "page", "url": page["url"], "openerId": opener})
        self.pages[tab] = page
        for item in self.list:
            if item["id"] == tab:
                item["url"] = page["url"]

    def request(self, tab, url, method="GET", navigation=False, headers=None, body=b"", status=200) -> None:
        event = {"tab": tab, "method": method, "url": url, "seq": self.seq, "navigation": navigation}
        self.seq += 1
        self.requests.append(event)
        if method == "GET":
            self.finished.append({**event, "status": status, "headers": headers or {}, "body": body})

    def tabs(self) -> list[dict]:
        return [dict(item) for item in self.list]

    def read(self, tab: str) -> dict:
        time.sleep(self.delay)
        self.reads.append(tab)
        if tab in self.broken:
            raise RuntimeError("the tab went away")
        return json.loads(json.dumps(self.pages[tab]))

    def capture(self, tab: str, mhtml: bool = False, hide=()) -> Capture:
        self.hidden.append(tuple(hide))
        return Capture(html="<p>synthetic</p>", screenshot=b"\x89PNG", why="", mhtml=None)

    def sequence(self) -> int:
        return self.seq

    def drain_requests(self) -> list[dict]:
        out, self.requests = self.requests, []
        return [{k: e[k] for k in ("tab", "method", "url", "seq", "navigation")} for e in out]

    def fetch_bodies(self, tabs, before) -> list[dict]:
        out, self.finished = self.finished, []
        return [e for e in out if e["tab"] in tabs and (before is None or e["seq"] < before)]

    def idle(self, seconds: float) -> None:
        time.sleep(seconds)


def config(tmp_path, **changes) -> Config:
    values = {
        "binding": synthetic_binding().dump(),
        "root": "/synthetic",
        "db_path": "/synthetic/state.db",
        "before": ["T0"],
        "recordings_dir": str(tmp_path / "recordings"),
        "rec_id": "greenhouse-acme-1",
        "run_id": "run-1",
        "job_id": "acme-ml-01",
        "url": URL,
        "company": "Acme",
        "title": "ML Engineer",
        "profile": str(tmp_path / "profile.json"),
        "timeout_seconds": 5,
        "interval_seconds": 1,
        "stuck_after": 3,
        "ignore_filled_on_page": None,
        "network_max_mb": 30,
    }
    values = {**values, **changes}
    values.setdefault("browser_profile", str(Path(values["root"]) / "browser/profile"))
    return Config(**values)


def fills(tmp_path):
    return tmp_path / "recordings" / "greenhouse-acme-1" / "fills" / "run-1"
