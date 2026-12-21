"""Own one ApplyPilot worker process, its browser checks, stop signal and masked log."""

import json
import subprocess
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass, field, replace
from pathlib import Path

from ..browser import browser_session, monitor, watchdog
from ..config import Settings
from ..network_dreaming import CURRENT
from ..network_experience import digest, scope
from .attempt import ApplyOutcome, ApplySpec, audit, classify, interrupted, last_url


@dataclass(repr=False)
class ApplicationWorker:
    """Keep live process state and unmasked output scoped to a single job."""

    spec: ApplySpec
    settings: Settings
    binding: browser_session.BrowserBinding
    operation: str
    log_path: Path
    mask: Callable[[str], str] | None
    mail_note: str
    texts: list[str] = field(default_factory=list, init=False)
    events: list[dict] = field(default_factory=list, init=False)
    pages: list[str] = field(default_factory=list, init=False)

    def run(self, prompt: str, launch: Callable[[], subprocess.Popen]) -> ApplyOutcome:
        """Serialize the final owner check and process launch with a user stop."""
        stop = watchdog.LIVE.begin(self.spec.job_id, self.spec.mode)
        try:
            try:
                chrome = self._watch_browser()
                proc = watchdog.LIVE.start_process(stop, lambda: self._start(launch))
            except browser_session.BrowserIdentityLost as error:
                return ApplyOutcome("pending", "browser_identity_lost_before_launch", [str(error)])
            if proc is None:
                return ApplyOutcome(
                    "pending", "stopped", ["你停下了这一步：这个岗位的 agent 还没起来，就不起了，网站上什么都没发生"]
                )
            return self._launched(proc, chrome, stop, prompt)
        finally:
            watchdog.LIVE.end(stop)

    def _watch_browser(self) -> monitor.ChromeWatch:
        expected = browser_session.scope(self.settings)
        chrome = monitor.ChromeWatch(
            self.binding,
            self.settings.apply.blocked_origins,
            own=(self.spec.resume_tab,),
            down_after=self.settings.apply.watchdog.down_after,
            expected=expected,
            control=True,
        )
        browser_session.validate_owner(self.binding, expected=expected)
        chrome.check()
        return chrome

    def _start(self, launch):
        browser_session.validate_owner(self.binding, expected=browser_session.scope(self.settings))
        return launch()

    def _launched(self, proc, chrome, stop, prompt) -> ApplyOutcome:
        # From this point no exception may be interpreted as failure to launch.
        try:
            why = self._follow(proc, chrome, stop, prompt)
        except browser_session.BrowserIdentityLost:
            why = "browser_identity_lost"
        except Exception:
            why = "runner_interrupted"
        output = "\n".join(text for text in self.texts if isinstance(text, str))
        result = classify(
            self.spec.mode,
            output,
            why,
            acted=bool(self.events),
            exit_code=getattr(proc, "returncode", None),
            stall_seconds=self.settings.apply.watchdog.stall_seconds,
            mail_note=self.mail_note,
        )
        return self._attach_report(replace(result, log=str(self.log_path)), chrome, output)

    def _attach_report(self, result: ApplyOutcome, chrome, output: str) -> ApplyOutcome:
        """Retain completed evidence even if a later reporting step fails."""
        try:
            seen = audit(self.events, self.spec.url)
            result = replace(result, other_sites=seen["other_sites"], emails=seen["emails"])
            result = replace(result, last_url=last_url(self.events))
            return replace(result, chrome=chrome.report(self.events, self.pages))
        except Exception:
            if result.reason in {"system_error", "no_result_line", "timeout", "stalled"}:
                uncertain = interrupted(self.spec.mode, output, "runner_interrupted")
                return replace(result, status=uncertain.status, reason=uncertain.reason, notes=uncertain.notes)
            return replace(result, notes=[*result.notes, "浏览器活动报告不完整，请核对现有结果。"])

    def _follow(self, proc, chrome, stop, prompt) -> str | None:
        limits = self.settings.apply.watchdog
        tree = watchdog.Tree(proc.pid)
        try:
            watchdog.LIVE.spawned(stop, proc.pid)
            with self.log_path.open("w", encoding="utf-8") as log:
                why = watchdog.follow(
                    proc,
                    prompt,
                    lambda line: self._record(log, line),
                    timeout=self.settings.apply.job_timeout_seconds,
                    stall=limits.stall_seconds,
                    drain=limits.drain_seconds,
                    interval=limits.interval_seconds,
                    stop=stop,
                    ticks=(tree.scan, chrome.check),
                )
            chrome.check()
            return why
        finally:
            try:
                tree.kill(alive=proc.poll() is None)
                with suppress(subprocess.TimeoutExpired):
                    proc.wait(timeout=10)
            finally:
                proc.stdout.close()

    def _record(self, log, line: str) -> None:
        watchdog.LIVE.touch()
        _read_line(line, self.texts, self.events, self.pages)
        active = CURRENT.get()
        if active:
            active[0].stream(active[1], line, scope(self.spec.url)[0], self.operation, job_id=self.spec.job_id)
        log.write(self.mask(line) if self.mask else _safe_stream_line(line))
        log.flush()


def _read_line(line: str, texts: list, events: list, pages: list) -> None:
    """One line of the agent's stream-json: its text and final result go to `texts`, its tool calls to `events`, the
    Page URLs its browser answered with to `pages`."""
    try:
        message = json.loads(line)
    except json.JSONDecodeError:
        texts.append(line.strip())
        return
    if not isinstance(message, dict):
        return
    if message.get("type") == "assistant":
        for block in message.get("message", {}).get("content", []):
            if block.get("type") == "text":
                texts.append(block.get("text", ""))
            elif block.get("type") == "tool_use":
                events.append({"name": block.get("name", ""), "input": block.get("input", {})})
    elif message.get("type") == "result":
        texts.append(message.get("result", "") or "")
    elif message.get("type") == "user":
        pages.extend(_page_urls((message.get("message") or {}).get("content") or []))


def _page_urls(blocks):
    """Read page addresses from tool results only, never from assistant prose."""
    for block in blocks:
        if not isinstance(block, dict) or block.get("type") != "tool_result":
            continue
        content = block.get("content")
        items = content if isinstance(content, list) else [{"text": content}]
        for item in items:
            if isinstance(item, dict) and isinstance(item.get("text"), str):
                yield from monitor.PAGE_URL.findall(item["text"])


def _safe_stream_line(line: str) -> str:
    """Default logs contain no model text, arguments, tool bodies or URL secrets."""
    try:
        value = json.loads(line)
    except ValueError:
        return '{"coverage":"missing_non_json"}\n'
    if not isinstance(value, dict):
        return '{"coverage":"missing_shape"}\n'
    message = value.get("message")
    content = message.get("content", []) if isinstance(message, dict) else []
    safe = []
    for item in content if isinstance(content, list) else []:
        if not isinstance(item, dict) or item.get("type") not in ("tool_use", "tool_result"):
            continue
        metadata = {"type": item["type"]}
        for key in ("id", "tool_use_id"):
            if key in item:
                metadata[key] = digest(str(item[key]))
        if isinstance(item.get("is_error"), bool):
            metadata["is_error"] = item["is_error"]
        safe.append(metadata)
    return json.dumps({"message": {"content": safe}, "coverage": "metadata_only"}) + "\n"
