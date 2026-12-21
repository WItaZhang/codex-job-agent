"""Match the original tab, check submission evidence and hand control to the person at a gate."""

import dataclasses
from collections.abc import Callable
from typing import Literal
from urllib.parse import urlparse

from ... import apply_bridge
from ...applications import apply_fill
from ...browser import notify
from ...domain import InvariantError
from ...form_fill import continuation as form_fill_continuation
from ...form_fill import readback as form_fill_readback
from ...form_fill import watch as form_fill_watch
from ...form_fill.models import ListEntry
from ...form_fill.redact import Redactor
from ...form_fill.runner import FormFillRunner, RunContext
from ...store import Store
from .. import shortlist
from ..context import ToolContext, _running
from . import applicants, forms, runner_inputs, runs

GATE_REPLIES = {
    "done": "好了：接着做",
    "skip": "跳过：这次不做，留在等你处理的清单上",
    "decline": "不处理了：算一次允许的失败",
    "submitted": "已投：你自己在页面上交了",
}


GATE_REPLY_SAID = {
    "done": "{name}：接着做",
    "skip": "{name}：这次跳过，留在清单上，标签页会关掉",
    "decline": "{name}：不处理了，记成一次允许的失败，标签页会关掉",
    "submitted": "{name}：记成你自己交的",
}


def held_tab(hold: dict, tabs: list[dict] | None) -> tuple[dict | None, int]:
    """Only the saved CDP id in the saved browser generation; never adopt a same-address replacement."""
    pages = [
        tab
        for tab in tabs or []
        if tab.get("type") == "page" and hold.get("generation") and tab.get("generation") == hold["generation"]
    ]
    target = next((tab for tab in pages if hold["tab_id"] and tab.get("id") == hold["tab_id"]), None)
    if target is None:
        return None, 0
    url = target.get("url", "")
    if not url:
        return None, 0
    same = [tab for tab in pages if form_fill_readback.same_url(tab.get("url", ""), url)]
    return (target if len(same) == 1 else None), len(same)


def resume_problem(hold, target, job_url):
    if target is None:
        if hold.get("closed_by_runner") and not hold["tab_id"] and not hold["generation"]:
            return None
        return "原标签页或浏览器身份无法验证；保留任务，不重新开始"
    parts = urlparse(target.get("url", ""))
    allowed = {urlparse(url or "").hostname for url in (job_url, hold["tab_url"])}
    if parts.scheme not in ("http", "https") or parts.hostname not in allowed:
        return "原标签页已到其他站点；保留任务，不重新开始"
    return None


def _own_submission(outcome):
    """Keep the historical reason code; observed receipt does not identify who submitted."""
    if outcome.status == "applied" and outcome.reason == "already_applied":
        return dataclasses.replace(outcome, reason="submitted_by_user")
    return outcome


@dataclasses.dataclass(frozen=True, repr=False)
class Continuation:
    """Shared resources of a resumed run. Each job rechecks its own hold and protection."""

    box: ToolContext
    writer: Store
    run: dict
    redactor: Redactor
    browser: FormFillRunner
    runner: Callable
    sheet: str
    entries: dict[str, ListEntry]
    ctx: RunContext | None

    def live_one(self, item: dict):
        """At a live gate, wait for the user before counting the result."""
        waits = 0
        while True:
            outcome = self.resume_one(item, live=True)
            if outcome is None or outcome.status != "held" or outcome.reason not in apply_fill.GATES:
                return outcome
            if waits >= self.box.settings.apply.gate_wait.max_waits:
                return _not_cleared(self.box, item, self.writer, self.browser)
            waits += 1
            answer, report = _wait_for_user(self.box, item, self.writer, self.run, self.browser)
            item["state"] = "running"
            if answer != "done":
                return _after_wait(self.box, answer, report, item, self.writer, self.run, self.browser, self.redactor)
            self.writer.set_resuming([item["job_id"]], True)

    def _blocked(self, job_id: str, reason: str, message: str):
        self.writer.set_resuming([job_id], False)
        return apply_bridge.ApplyOutcome("held", reason, [message])

    def resume_one(self, item: dict, *, live: bool = False):
        """Never adopt a replacement tab. Duplicates stay held without starting an attempt."""
        job_id = item["job_id"]
        hold = self.writer.hold(job_id)
        if item["mode"] == "submit" and applicants.submission_block(self.box, job_id, item["companies"]):
            return self._blocked(
                job_id, "protection_changed", "公司保护变化或名单不可读取；未启动恢复，原门槛及次数保留，请重新准备。"
            )
        try:
            tabs = self.browser.targets()
        except Exception:
            return self._blocked(job_id, "continuation_blocked", "无法验证原浏览器；未重新开始")
        target, count = held_tab(hold, tabs)
        if count > 1:
            self.writer.set_resuming([job_id], False)
            return None
        if problem := resume_problem(hold, target, self.box.store.job(job_id).url):
            return self._blocked(job_id, "continuation_blocked", problem)

        attempt = {"batch_id": hold["batch_id"], "phase": "resume", "mode": item["mode"], "via": item["via"]}
        receipt = self._receipt(target)
        if self.run["stop"]:
            self.writer.set_resuming([job_id], False)
            return apply_bridge.ApplyOutcome("pending", "stopped", ["你停下了这一步：这个岗位没有接着做，仍等你处理"])
        if receipt:
            return _received(job_id, receipt, self.writer, self.redactor, attempt, "held_tab_received")

        if item["mode"] == "submit":
            try:
                spec = self._submission(item, target)
            except (InvariantError, OSError):
                return self._blocked(job_id, "protection_changed", "恢复前置校验变化；保留原门槛，请重新准备。")
            outcome = forms.masked(self.runner(spec), self.redactor)
        else:
            entry = self.entries[job_id]
            source = _source(self.writer, hold, entry) if target else None
            outcome = forms.continue_fill(self.box, entry, self.ctx, source)
        return _record_resume(self.writer, item, hold, outcome, attempt, live)

    def _receipt(self, target: dict | None) -> str | None:
        if target is None:
            return None
        try:
            state = self.browser.tab_state(target)
        except Exception:  # The runner checks again before any submission.
            return None
        return state.received if state is not None else None

    def _submission(self, item: dict, target: dict | None):
        job_id = item["job_id"]
        if applicants.submission_block(self.box, job_id, item["companies"]):
            raise InvariantError("Company protection changed")
        current = runner_inputs.application_spec(self.box, job_id, "submit", item["companies"])
        return dataclasses.replace(
            current,
            sheet=self.sheet,
            resume=True,
            resume_url=target.get("url") if target else None,
            resume_tab=str(target["id"]) if target else None,
            resume_generation=target["generation"] if target else None,
        )


def _source(writer: Store, hold: dict, entry: ListEntry) -> form_fill_continuation.Source:
    previous = next((a.get("run_id") for a in reversed(writer.apply_attempts()) if a["job_id"] == entry.id), None)
    return form_fill_continuation.Source(
        previous or "",
        entry.id,
        entry.url,
        entry.company,
        entry.title,
        hold["tab_url"],
        hold["tab_id"],
        hold["generation"],
        hold["held_at"],
        hold["reason"],
    )


def _record_resume(writer: Store, item: dict, hold: dict, outcome, attempt: dict, live: bool):
    job_id = item["job_id"]
    if runs.stopped(outcome):
        writer.set_resuming([job_id], False)
        return outcome
    outcome = _own_submission(outcome)
    if item["mode"] == "submit":
        note = forms.outcome_note(outcome)
    else:
        note = apply_fill.note(outcome.reason, outcome.conclusion, outcome.run_id, outcome.notes)
        attempt["run_id"] = outcome.run_id
    if outcome.reason in (
        "network_paused",
        "browser_identity_lost_before_launch",
        "browser_identity_lost",
        "tab_lost",
        "system_error",
    ):
        writer.set_resuming([job_id], False)
        return dataclasses.replace(
            outcome,
            status="held",
            reason="continuation_blocked",
            notes=(*outcome.notes, "原任务保留，未自动重新开始；先核对浏览器和原页"),
        )
    if outcome.reason == "submitted_by_user":
        writer.record_decision(
            None,
            "observed_submission",
            {
                "job_id": job_id,
                "actor": "unknown",
                "evidence": "runner_already_applied",
                "legacy_reason": "submitted_by_user",
            },
        )
    hold_row = None
    if live and outcome.status == "held" and outcome.reason in apply_fill.GATES:  # the user is here
        hold_row = forms.make_hold(item, hold["phase"], hold["batch_id"], outcome, times=hold["times"])
    elif (
        outcome.status == "held" and hold["times"] >= 2 and outcome.reason != "interrupted"
    ):  # at most two holds per job
        outcome = dataclasses.replace(outcome, status="failed")
        note = f"{outcome.reason}；第三次卡在门槛，算一次允许的失败；{note or ''}".rstrip("；")
    elif outcome.status == "held":
        hold_row = forms.make_hold(item, hold["phase"], hold["batch_id"], outcome, times=hold["times"] + 1)
    writer.record_application_result(
        job_id, outcome.status, note, attempt={**attempt, "reason": outcome.reason}, hold=hold_row
    )
    return outcome


def _received(job_id, received: str, writer: Store, redactor, attempt: dict, evidence: str):
    """A job's tab says the application was received: the user's own
    submission as far as the count goes; who submitted is not known."""
    writer.record_decision(
        None,
        "observed_submission",
        {"job_id": job_id, "actor": "unknown", "evidence": evidence, "legacy_reason": "submitted_by_user"},
    )
    said = f"原标签页写着「{redactor.mask(received)}」"
    writer.record_application_result(
        job_id, "applied", f"submitted_by_user；{said}", attempt={**attempt, "reason": "submitted_by_user"}
    )
    return apply_bridge.ApplyOutcome("applied", "submitted_by_user", [said])


def _kept_tab(hold: dict | None) -> dict | None:
    """A held job's tab as the list keeps it, when it can be found again: its id in a known Chrome."""
    if not hold or not hold["tab_id"] or not hold["generation"]:
        return None
    return {"id": hold["tab_id"], "url": hold["tab_url"], "generation": hold["generation"]}


def _wait_for_user(box: ToolContext, item, writer, run, browser) -> tuple[str, str | None]:
    """Wait for the user at a gate, at most apply.gate_wait.timeout_seconds, without
    an agent and without touching the page: a stop, the user's reply, the time limit, the tab closed, or the page
    saying it was received. Returns the answer (done, skip, decline, submitted, stop, timeout, closed, received)
    and the user's report."""
    hold = writer.hold(item["job_id"])
    wait = box.settings.apply.gate_wait
    since = box.clock()
    job = box.store.job(item["job_id"])
    item["state"] = "needs_you"
    item["waiting"] = {
        "since": since,
        "gate": hold["reason"],
        "site": urlparse(hold["tab_url"] or job.url or "").hostname,
        "todo": hold["note"],
    }
    run["reply"] = None
    _notify_now(box, item, hold["reason"])
    tab, seen = _kept_tab(hold), {}

    def interrupt():
        if run["stop"]:
            return "stop", None
        reply, run["reply"] = run["reply"], None
        return reply

    def look(_, current: dict) -> str | None:  # only when the address moved: a glance at where the page stands
        url = current.get("url", "")
        if "url" not in seen:
            seen["url"] = url
        elif not form_fill_readback.same_url(url, seen["url"]):
            seen["url"] = url
            try:
                state = browser.tab_state(current)
            except Exception:  # noqa: BLE001 - the glance failed: keep waiting
                state = None
            if state is not None and state.received:
                item["waiting"]["received"] = state.received
                return "received"
        return None

    said, ended = form_fill_watch.wait(
        browser,
        {item["job_id"]: tab} if tab is not None else {},
        since=since,
        clock=box.clock,
        sleep=box.sleep,
        poll_seconds=wait.poll_seconds,
        timeout_seconds=wait.timeout_seconds,
        interrupt=interrupt,
        look=look,
    )
    if said == "ended":  # the tab was closed, or the page says it was received
        return ended[item["job_id"]], None
    return ("timeout", None) if said == "timeout" else said


def _notify_now(box: ToolContext, item: dict, reason: str) -> None:
    """The notification that one job of a live re-run needs the user now."""
    notifier = box.notifier or (notify.mac if box.settings.apply.notify else None)
    try:
        if notifier:
            notifier(*notify.now(item["n"], item["company"] or item["title"], reason))
    except Exception:  # noqa: BLE001 - a notification never stops applying; apply_status says it too
        pass


def _close_kept_tab(box: ToolContext, hold, browser) -> bool:
    tab = _kept_tab(hold)
    if tab is not None:
        try:
            return browser.close_tab(tab) is True
        except Exception:  # noqa: BLE001 - the job's record does not depend on it
            pass
    return False


def _after_wait(box: ToolContext, answer, report, item, writer, run, browser, redactor):
    """How a wait at a gate ended, recorded."""
    job_id = item["job_id"]
    hold = writer.hold(job_id)
    reason = hold["reason"]
    if answer == "stop":  # still on the list, its tab kept: it can be taken over later
        return apply_bridge.ApplyOutcome("pending", "stopped", ["你停下了：这个岗位留在等你处理的清单上，标签页留着"])
    if answer == "received":
        attempt = {"batch_id": hold["batch_id"], "phase": "resume", "mode": item["mode"], "via": item["via"]}
        said = item["waiting"]["received"]
        return _received(job_id, said, writer, redactor, attempt, "live_tab_received")
    if answer in ("submitted", "decline"):  # the user's own report, as mark_applications records it
        if answer == "decline":
            _close_kept_tab(box, hold, browser)
        status = "applied" if answer == "submitted" else "skipped"
        with writer.exclusive():  # one transaction, as mark_applications writes it
            same = shortlist.same_posting(box, writer.applications())
            others = [j for j in same.get(job_id, []) if j != job_id]
            shortlist.record_marks(writer, [job_id], others, status, "user", report)
        said = "你说已投" if answer == "submitted" else "你说不处理了"
        return apply_bridge.ApplyOutcome(status, None if answer == "submitted" else reason, [said])
    if answer in ("skip", "closed"):  # back on the list, not counted
        if answer == "skip":
            if _close_kept_tab(box, hold, browser):
                writer.update_hold(job_id, tab_id=None, generation=None, closed_by_runner=True)
        else:
            writer.update_hold(job_id, tab_id=None, generation=None, closed_by_runner=False)
        said = "你说跳过：留在等你处理的清单上" if answer == "skip" else "标签页被关掉了：算跳过，留在清单上"
        return apply_bridge.ApplyOutcome("held", reason, [said])
    return _not_cleared(box, item, writer, browser)  # timeout


def _not_cleared(box: ToolContext, item, writer, browser):
    """A gate the user did not clear in time in a live re-run: its tab is closed and
    it counts as one gate not cleared; the third one fails the job at its gate."""
    job_id = item["job_id"]
    hold = writer.hold(job_id)
    reason = hold["reason"]
    closed = _close_kept_tab(box, hold, browser)
    if hold["times"] >= 2:
        note = f"{reason}；第三次卡在门槛（在场重跑时没处理完）；{hold['note'] or ''}".rstrip("；")
        attempt = {"batch_id": hold["batch_id"], "phase": "resume", "mode": item["mode"], "via": item["via"]}
        writer.record_application_result(job_id, "failed", note, attempt={**attempt, "reason": reason})
        return apply_bridge.ApplyOutcome("failed", reason, ["第三次卡在门槛（在场重跑时没处理完）"])
    writer.update_hold(
        job_id,
        times=hold["times"] + 1,
        **({"tab_id": None, "generation": None, "closed_by_runner": True} if closed else {}),
    )
    return apply_bridge.ApplyOutcome("held", reason, ["在场重跑时没处理完：留在等你处理的清单上"])


def gate_reply(
    box: ToolContext,
    answer: Literal["done", "skip", "decline", "submitted"],
    job_id: str | None = None,
    user_report: str | None = None,
) -> dict:
    """Pass on what the user said about the job a live re-run of the gate list waits at now (apply_status
    `needs_you`): done (好了: the gate is cleared, go on), skip (跳过: not now, it stays
    on the list), decline (不处理了: an allowed failure at its gate) or submitted (已投: the user submitted it in
    the tab). decline and submitted are the user's own report: call them only on an actual user message. It
    never submits anything itself; done lets the re-run go on as prepared, careful companies still stop before
    submit."""
    if answer not in GATE_REPLIES:
        raise InvariantError(f"answer is one of {list(GATE_REPLIES)}, not {answer!r}")
    run = box._apply_run
    item = None
    if _running(run) and run["phase"] == "resume":
        item = next((item for item in run["jobs"] if item["state"] == "needs_you"), None)
    if item is None:
        raise InvariantError("现在没有在场重跑的岗位在等你处理（apply_status 的 needs_you）")
    name = f"{item['n']} {item['company'] or item['title']}"
    if job_id is not None and job_id != item["job_id"]:
        raise InvariantError(f"现在等你的是 {item['job_id']}（{name}），不是 {job_id}")
    run["reply"] = (answer, user_report)
    return {"job_id": item["job_id"], "answer": answer, "message": GATE_REPLY_SAID[answer].format(name=name)}
