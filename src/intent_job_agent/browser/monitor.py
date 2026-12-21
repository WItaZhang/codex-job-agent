"""Read-only monitoring of application tabs and changes outside the current agent."""

import re
import time
from datetime import datetime
from urllib.parse import urlsplit

from . import BrowserIdentityLost, ChromeDown, browser_session

CHROME_USE = "可能有人在用投递用的 Chrome"
IGNORED = ("chrome-extension://", "devtools://")  # not tabs a person uses (as readback.IGNORED_SCHEMES)
PAGE_URL = re.compile(r"Page URL: (\S+)")


def _clock(at: float) -> str:
    return datetime.fromtimestamp(at).strftime("%H:%M:%S")


def cdp_targets(binding, timeout: float = 3.0, *, expected) -> list[dict]:
    """Verified browser metadata only: no HTTP rediscovery or page attachment."""
    return browser_session.targets(binding, expected=expected)


def _host(url: str) -> str:
    parts = urlsplit(str(url))
    return (parts.hostname or "").lower() if parts.scheme in ("http", "https") else ""


def _same(a: str, b: str) -> bool:
    return a.split("#", 1)[0].rstrip("/") == b.split("#", 1)[0].rstrip("/")


def _tab_action(event: dict) -> str | None:
    """What an agent tool call did to the tabs: "new", "close" or nothing."""
    tool, data = str(event.get("name", "")).rsplit("__", 1)[-1], event.get("input") or {}
    if tool == "browser_tabs":
        return data.get("action") if data.get("action") in ("new", "close") else None
    return {"browser_tab_new": "new", "browser_tab_close": "close", "browser_close": "close"}.get(tool)


class ChromeWatch:
    """The applying Chrome's tabs while one agent works, listed every few seconds (`check`), never touched: the tabs
    open before it started, every tab seen since with the tab that opened it and the addresses it showed, and when
    Chrome stopped answering. `report` tells what changed that the agent's own tool calls do not explain. `own`: tabs
    open before the run that the agent works in (a resumed job's held tab)."""

    def __init__(
        self,
        binding,
        blocked_origins,
        targets=cdp_targets,
        clock=time.time,
        own=(),
        down_after: int = 3,
        *,
        expected,
        control=False,
    ):
        self.binding, self._targets, self._clock = binding, targets, clock
        self.expected = expected
        self.control = control
        self.own = {tab_id for tab_id in own if tab_id}
        self.down_after = down_after  # misses in a row before Chrome counts as gone: one slow answer is not
        self.misses, self.first_miss = 0, None
        self.blocked = {(urlsplit(o).hostname or "").lower().removeprefix("www.") for o in blocked_origins} - {""}
        self.before: dict[str, str] | None = None  # the tabs open before the agent started, and their addresses
        self.tabs: dict[str, dict] = {}  # every tab seen: its opener and the addresses it showed
        self.present: set[str] = set()  # the tabs at the last check
        self.down: float | None = None  # when Chrome stopped answering, after it had answered
        self.up: float | None = None  # when it answered again

    def check(self) -> None:
        now = self._clock()
        try:
            if self.control:
                browser_session.validate_owner(self.binding, expected=self.expected)
            listed = (
                self._targets(self.binding, expected=self.expected)
                if self._targets is cdp_targets
                else self._targets(self.binding)
            )
        except ChromeDown as error:
            if isinstance(error, browser_session.BrowserProbeTimeout):
                # A timeout says nothing about identity. Recheck independent evidence,
                # including changes made while the blocking socket operation waited.
                if self.control:
                    browser_session.validate_owner(self.binding, expected=self.expected)
                else:
                    browser_session.validate_os(self.binding, expected=self.expected)
                    browser_session.validate_generation(self.binding, expected=self.expected)
            self.misses += 1
            self.first_miss = self.first_miss if self.misses > 1 else now
            if self.misses >= self.down_after and self.down is None:
                self.down = self.first_miss
            return
        except BrowserIdentityLost:
            raise
        except Exception:
            return
        pages = [t for t in listed if t.get("type") == "page" and not str(t.get("url", "")).startswith(IGNORED)]
        self.misses = 0
        if self.down is not None and self.up is None:
            self.up = now
        if self.before is None:
            self.before = {t["id"]: str(t.get("url", "")) for t in pages}
        for t in pages:
            entry = self.tabs.setdefault(t["id"], {"opener": t.get("openerId"), "urls": []})
            if str(t.get("url", "")) not in entry["urls"]:
                entry["urls"].append(str(t.get("url", "")))
        self.present = {t["id"] for t in pages}

    def _personal(self, host: str) -> bool:
        """A site the agent cannot open (apply.blocked_origins and their subdomains) or a school system."""
        return any(host == site or host.endswith("." + site) for site in self.blocked) or "edu" in host.split(".")

    def report(self, events: list[dict], pages=()) -> list[str]:
        """What changed in the applying Chrome that the agent's own tool calls (`events`; `pages`: the Page URLs its
        browser answered with) do not explain, one short line each, naming only sites:
        Chrome stopped answering; more new tabs without an opener than the agent opened; more of them closed than the
        agent closed; tabs open before the run closed or moved; a tab of the run on a site the agent cannot open."""
        lines = []
        if self.down is not None:  # then the tabs are compared all the same
            line = f"投递用的 Chrome 从 {_clock(self.down)} 起探测连续超时（未据此判定浏览器关闭或身份失效）"
            lines.append(line + (f"，{_clock(self.up)} 又响应了" if self.up is not None else ""))
        if self.before is None:
            return lines
        actions = [_tab_action(event) for event in events]
        visited = {_host((e.get("input") or {}).get("url", "")) for e in events} | {_host(url) for url in pages}
        new = {tab_id: entry for tab_id, entry in self.tabs.items() if tab_id not in self.before}
        # Opened without an opener and used: a blank tab nobody used (Playwright may open one) says nothing.
        bare = {
            tab_id: entry
            for tab_id, entry in new.items()
            if not entry["opener"] and any(url not in ("", "about:blank") for url in entry["urls"])
        }
        extra = len(bare) - actions.count("new")
        if extra > 0:
            hosts = sorted({h for e in bare.values() for h in map(_host, e["urls"]) if h and h not in visited})
            lines.append(f"运行中多了 {extra} 个不是 agent 开的新标签页（{'、'.join(hosts) or '新标签页'}）")
        gone = len([tab_id for tab_id in bare if tab_id not in self.present]) - actions.count("close")
        if gone > 0:
            lines.append(f"这次运行开的标签页有 {gone} 个被关掉了，不是 agent 关的")
        old = {tab_id: url for tab_id, url in self.before.items() if tab_id not in self.own}
        shut = [tab_id for tab_id in old if tab_id not in self.present]
        moved = {
            tab_id: [u for u in self.tabs[tab_id]["urls"] if not _same(u, url)]
            for tab_id, url in old.items()
            if tab_id in self.present
        }
        moved = {tab_id: urls for tab_id, urls in moved.items() if urls}
        if shut or moved:
            counts = [f"{len(shut)} 个被关掉"] * bool(shut) + [f"{len(moved)} 个换了地址"] * bool(moved)
            hosts = sorted({_host(u) for urls in moved.values() for u in urls} - {""})
            lines.append("开始前就开着的标签页里，" + "、".join(counts) + (f"（{'、'.join(hosts)}）" if hosts else ""))
        personal = sorted({h for e in new.values() for h in map(_host, e["urls"]) if h and self._personal(h)})
        if personal:
            lines.append(f"这次运行开的标签页打开过 {'、'.join(personal)}：agent 打不开这类网站")
        return lines
