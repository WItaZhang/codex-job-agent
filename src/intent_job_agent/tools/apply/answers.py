"""Read back edited open answers and collect the applicant’s explicit choices."""

import json
import threading
from pathlib import Path

from ...applications import applicant as applicant_files
from ...applications import open_answer_pairs as pairs_store
from ...applications import open_answers
from ...browser import browser_session
from ...domain import InvariantError
from ...form_fill import runner as form_fill
from ...form_fill import watch as form_fill_watch
from ...form_fill.columns import mask_snapshot
from ...form_fill.redact import Redactor
from ...store import Store
from ..context import ToolContext, _running
from . import session


def _bank_path(box: ToolContext) -> Path | None:
    """The open-answer bank applicant.yaml names, or None (not configured, or applicant.yaml unreadable)."""
    try:
        return applicant_files.load(box.data_dir, box.settings.apply.applicant_dir).open_answers
    except Exception:  # noqa: BLE001 - no bank to offer
        return None


def _redactor(applicant) -> Redactor:
    """The contact redactor from profile.json, read by code only; its values never leave this process."""
    try:
        return Redactor.from_profile(json.loads(applicant.profile.read_text(encoding="utf-8")))
    except (OSError, ValueError) as error:
        raise InvariantError(f"profile.json 读不出来（{type(error).__name__}）") from None


def own_watch(box: ToolContext, row: dict) -> bool:
    """Whether an apply_running row is this server's watch of filled tabs, still open."""
    watch = box._watch
    return watch is not None and not watch.get("closed") and row.get("run_id") == watch["run_id"]


def watch_after_run(box: ToolContext) -> None:
    """At the end of a run: watch the filled tabs whose pairs wait for a final. Never breaks the run's end."""
    try:
        _start_watch(box)
    except Exception:  # noqa: BLE001 - the pairs go on waiting; open_answer_pairs starts the watch again
        pass


def _start_watch(box: ToolContext, read_now: set[str] | None = None) -> dict | None:
    """Watch the tabs of the pairs waiting for a final while no run uses the applying Chrome.
    `read_now`: the applicant said they are done editing those jobs (an empty set: all of them); a watch that
    runs reads them at once. Returns the watch, or None (nothing waits, or a run holds the Chrome)."""
    if box.settings.execution_mode == "local_only":
        return None
    watch = box._watch
    if watch is not None and not watch.get("closed"):
        if read_now is not None:
            asked = watch.get("read_now")
            watch["read_now"] = set() if not read_now or asked == set() else {*(asked or ()), *read_now}
        return watch
    if _running(box._apply_run) or _running(box._form_fill_run):
        return None
    if not any(pair.status == "watching" for pair in pairs_store.PairStore(session.pairs_dir(box)).all()):
        return None
    watch = {
        "run_id": f"{pairs_store.WATCH_PREFIX}{form_fill.new_run_id()}",
        "status": "running",
        "stop": False,
        "read_now": read_now,
        "since": None,
        "closed": False,
        "thread": None,
        "error": None,
    }
    box._watch = watch
    if not box.watch_in_background:
        _watch_work(box, watch)
        return watch
    thread = threading.Thread(target=_watch_work, args=(box, watch), name="intent-agent-open-answers", daemon=True)
    watch["thread"] = thread
    try:
        thread.start()
    except RuntimeError:
        watch.update(status="failed", closed=True)
        raise
    return watch


def end_watch(box: ToolContext, wait: bool = True) -> bool:
    """Stop this server's watch of filled tabs, if one runs; `wait`: until its thread has given up the applying
    Chrome. Its pairs go on waiting. Returns whether a watch was running."""
    watch = box._watch
    if watch is None or watch.get("closed"):
        return False
    watch["stop"] = True
    thread = watch.get("thread")
    if wait and thread is not None and thread is not threading.current_thread():
        limit = box.settings.open_answers.watch
        thread.join(limit.read_seconds + limit.poll_seconds + 5)
        if thread.is_alive():
            raise InvariantError("读回开放题定稿的那一次读还没完（页面上可能开着对话框），过一会儿再试")
    return True


def _watch_work(box: ToolContext, watch: dict) -> None:
    """Only a successfully reserved browser may be read. Active applications take precedence."""
    owner, writer = None, None
    try:
        owner = session.process_owner(box)
        writer = Store(box.store.path, box.settings)
        writer.begin_activity(owner, "form_fill", run_id=watch["run_id"])
    except Exception:  # noqa: BLE001 - a run took the Chrome first: the pairs go on waiting
        if writer is not None:
            writer.db.close()
        watch.update(status="busy", closed=True)
        return
    try:
        watch["status"] = "stopped" if watch["stop"] else _AnswerWatch(box, watch).run()
    except browser_session.BrowserIdentityLost:  # a run took over the Chrome, or the Chrome went away
        watch["status"] = "stopped"
    except Exception as error:  # noqa: BLE001 - the pairs go on waiting
        watch.update(status="failed", error=type(error).__name__)
    finally:
        try:
            writer.end_activity(owner, run_id=watch["run_id"])
        finally:
            writer.db.close()
            watch["closed"] = True


class _AnswerWatch:
    """Read-only observations for one Chrome reservation. Group fields by their original tab."""

    def __init__(self, box: ToolContext, watch: dict):
        self.watch = watch
        self.clock, self.sleep = box.clock, box.sleep
        self.limits = box.settings.open_answers
        applicant = applicant_files.load(box.data_dir, box.settings.apply.applicant_dir)
        self.redactor = _redactor(applicant)
        self.store = pairs_store.PairStore(session.pairs_dir(box), self.redactor)
        self.browser = session.open_browser(box, applicant)
        self.pairs = {p.id: p for p in self.store.all() if p.status == "watching"}
        self.tabs: dict[tuple, dict] = {}
        self.members: dict[tuple, list[str]] = {}
        for pair in self.pairs.values():
            key = pair.tab.id, pair.tab.generation
            self.tabs[key] = {"id": pair.tab.id, "generation": pair.tab.generation}
            self.members.setdefault(key, []).append(pair.id)

    def settle(self, pair_ids, how, why=None) -> None:
        for pid in pair_ids:
            pair = pairs_store.settle(
                self.pairs[pid], how, self.watch["run_id"], pairs_store.now(), self.limits.pairs.rewritten_above, why
            )
            self.pairs[pid] = pair
            self.store.save(pair)

    def look(self, key, current: dict) -> tuple[str | None, set[str]]:
        """Return a terminal tab state, or the fields actually visible in this snapshot."""
        ids = self.members[key]
        if not pairs_store.on_site(self.pairs[ids[0]], str(current.get("url", ""))):
            return "left", set()
        try:
            state, snap = self.reader.read(current)
        except browser_session.BrowserIdentityLost:
            raise
        except Exception:  # A failed read is retried on the next poll.
            return None, set()
        if state.received:  # Never record field values from a receipt page.
            return "received", set()
        masked, _, _ = mask_snapshot(snap, self.redactor, {})
        at, shown = pairs_store.now(), set()
        for pid in ids:
            if pairs_store.find_field(masked.fields, self.pairs[pid].field) is None:
                continue
            shown.add(pid)
            seen = pairs_store.observe(self.pairs[pid], masked.fields, self.watch["run_id"], at)
            if seen is not None:
                self.pairs[pid] = seen
                self.store.save(seen)
        return None, shown

    def read_now(self, wanted: set[str]) -> None:
        """The user is done editing. Settle only fields they could see on the selected tabs."""
        self.reader.poll()
        try:
            listed = self.browser.targets()
        except Exception:
            return
        if listed is None:
            return
        for key, tab in list(self.tabs.items()):
            ids = self.members[key]
            if wanted and self.pairs[ids[0]].job_id not in wanted:
                continue
            current = form_fill_watch.find_tab(listed, tab)
            how, shown = ("closed", set()) if current is None else self.look(key, current)
            if how is not None:
                self.settle(ids, how)
            else:
                self.settle(sorted(shown), "user_done")
                self.members[key] = [pid for pid in ids if pid not in shown]
                if self.members[key]:
                    continue
            del self.tabs[key], self.members[key]

    def interrupt(self) -> str | None:
        if self.watch["stop"]:
            return "stop"
        return "read_now" if self.watch.get("read_now") is not None else None

    def run(self) -> str:
        if self.browser.open_tabs() is None:
            self.settle(
                list(self.pairs), "closed", "投递用的 Chrome 没开着，标签页已经不在了；交上之前最后是什么不知道"
            )
            return "done"
        self.browser.ensure_chrome()
        self.reader = self.browser.watch_reader()
        try:
            return self.wait()
        finally:
            self.reader.disconnect()

    def wait(self) -> str:
        since = self.watch["since"] = self.clock()
        while self.tabs:
            said, ended = form_fill_watch.wait(
                self.browser,
                self.tabs,
                since=since,
                clock=self.clock,
                sleep=self.sleep,
                poll_seconds=self.limits.watch.poll_seconds,
                timeout_seconds=self.limits.watch.timeout_seconds,
                interrupt=self.interrupt,
                look=lambda key, current: self.look(key, current)[0],
                each_poll=self.reader.poll,
            )
            for key, how in ended.items():
                self.settle(self.members.pop(key), how)
            if said == "stop":
                return "stopped"
            if said == "timeout":
                return "timeout"
            if said == "read_now":
                wanted, self.watch["read_now"] = self.watch["read_now"], None
                self.read_now(wanted)
        return "done"


def pairs_hint(box: ToolContext) -> dict | None:
    """What apply_status and form_fill_status say about the open-answer pairs, when something waits."""
    try:
        pairs = pairs_store.PairStore(session.pairs_dir(box)).all()
        bank = bool(pairs) and _bank_path(box) is not None
        limit = box.settings.open_answers.pairs.ask_reason_above
        waiting = sum(1 for pair in pairs if pair.status == "watching")
        asked = sum(len(pairs_store.questions(p, ask_reason_above=limit, bank=bank)) for p in pairs)
    except Exception:  # noqa: BLE001 - a status call never fails over the pairs
        return None
    if not (waiting or asked):
        return None
    watch = box._watch
    return {
        "waiting": waiting,
        "questions": asked,
        "watching": bool(watch is not None and not watch.get("closed")),
        "see": "open_answer_pairs",
    }


def _watch_view(box: ToolContext) -> dict | None:
    watch = box._watch
    if watch is None:
        return None
    view = {"run_id": watch["run_id"], "status": watch["status"]}
    limit = box.settings.open_answers.watch.timeout_seconds
    if watch["status"] == "running" and watch.get("since") is not None:
        # no limit (null): it watches while this tool service runs and pairs wait
        view["seconds_left"] = None if limit is None else max(0, int(limit - (box.clock() - watch["since"])))
    return view


def open_answer_pairs(box: ToolContext, read_now: bool = False, job_ids: list[str] | None = None) -> dict:
    """The applicant's open answers as draft/final pairs: the pairs still waiting for
    the applicant's final, the watch of their tabs, and the questions waiting for the applicant, each with
    numbered options (options first, the applicant's own words last, 0 skips). Ask them as they are and pass
    the actual reply on with open_answer_choice; never answer for the applicant. Call it after a step or a fill
    and when the applicant comes back to check the filled tabs: when nothing watches the tabs of waiting pairs, it
    starts watching them (code only reads the pages; it never clicks, types or submits). `read_now=true` when the
    applicant says they are done editing ("改完了") but has not submitted yet: those jobs' tabs (`job_ids`, or
    all) are read at once. It never returns a draft or a final: they are in the files under `pairs_dir`."""
    wanted = set(job_ids or []) if read_now else None
    busy = _running(box._apply_run) or _running(box._form_fill_run)
    _start_watch(box, read_now=wanted)
    store = pairs_store.PairStore(session.pairs_dir(box))
    pairs = store.all()
    bank = _bank_path(box) is not None
    limit = box.settings.open_answers.pairs.ask_reason_above
    asked = [q for pair in pairs for q in pairs_store.questions(pair, ask_reason_above=limit, bank=bank)]
    waiting = [
        {key: getattr(pair, key) for key in ("job_id", "company", "title", "type")}
        | {"pair_id": pair.id, "question": pair.field.question}
        for pair in pairs
        if pair.status == "watching"
    ]
    watch = _watch_view(box)
    lines = []
    if waiting:
        jobs = len({item["job_id"] for item in waiting})
        if busy:
            lines.append(f"{len(waiting)} 道开放题在等定稿：一步或一次填表在跑，跑完以后代码接着看那 {jobs} 个标签页。")
        elif watch is not None and watch["status"] == "running":
            lines.append(
                f"正在只读地看着 {jobs} 个填好的标签页（{len(waiting)} 道开放题）："
                "申请人改完交上、关掉标签页时读回定稿。"
            )
        else:
            lines.append(f"{len(waiting)} 道开放题在等定稿（{jobs} 个标签页）；申请人回来检查时再调一次，就接着看。")
        lines.append("申请人改完了、还不想马上交，说“改完了”就调 read_now=true，代码马上读一次。")
    if asked:
        lines.append(
            f"有 {len(asked)} 道选择题等申请人回答：照选项问，选项在前、他自己写的在后；"
            "只转告他实际的回答（open_answer_choice），他写的话照原样传。"
        )
    if not lines:
        lines.append("没有在等定稿的开放题，也没有要问申请人的选择题。")
    result = {
        "watch": watch,
        "waiting": waiting,
        "questions": asked,
        "pairs_dir": str(session.pairs_dir(box)),
        "message": "".join(lines),
    }
    if read_now:
        result["reading_now"] = sorted(wanted) or "all"
    return result


def open_answer_choice(
    box: ToolContext,
    question_id: str,
    option: int,
    user_report: str,
    text: str | None = None,
    question_type: str | None = None,
    renderings: list[str] | None = None,
) -> dict:
    """Pass on the applicant's actual reply to one question from open_answer_pairs: `option` as shown (0 skips and
    records nothing). `user_report`: the applicant's reply or where it is;
    required, never choose for them. `text`: the applicant's own words, verbatim, for "其他（我自己说）" and the
    options where they write the entry themselves; never rewrite them. `question_type`: for "收进，但题型改成另一
    种". `renderings`: only when the applicant wrote their own words for the bank in Chinese: 2-3 faithful English
    renderings, nothing added, which become a new question for them to pick from. Into the bank goes the final
    as read back, or the applicant's own words, or the rendering they picked, unchanged, through the bank's one
    checked entry point; contact details or a section over the budget keep it out, and the question then offers
    不收 / 我改一下再收. Nothing here edits a text."""
    pair_id, _, question = question_id.rpartition(":")
    if not pair_id or question not in ("reason", "promote", "render"):
        raise InvariantError(f"不是 open_answer_pairs 给的选择题编号：{question_id}")
    applicant = applicant_files.load(box.data_dir, box.settings.apply.applicant_dir)
    bank = applicant.open_answers
    if question != "reason" and bank is None:
        raise InvariantError("还没有答案库：applicant.yaml 没写 open_answers（docs/usage.md 开放题答案库一节）")
    redactor = _redactor(applicant)
    store = pairs_store.PairStore(session.pairs_dir(box), redactor)
    pair = store.load(pair_id)
    limits = box.settings.open_answers

    def promote(entry: dict) -> str:
        return open_answers.add_entry(bank, entry, redactor, limits.max_chars).id

    try:
        updated, done = pairs_store.apply_choice(
            pair,
            question,
            option,
            user_report=user_report,
            text=text,
            question_type=question_type,
            renderings=renderings,
            ask_reason_above=limits.pairs.ask_reason_above,
            bank=bank is not None,
            promote=promote,
        )
    except InvariantError as error:  # an error may quote the bank's text
        raise InvariantError(redactor.mask(str(error))) from None
    store.save(updated)
    said = {
        "reason": "记下了原因",
        "skipped": "跳过了：什么都不记",
        "declined": "不收：记下了这个选择",
        "renderings": "记下了你写的话；请从几个英文译法里选一个（open_answer_pairs 里的新问题）",
    }
    if done["recorded"] == "promoted":
        message = f"收进答案库了：{done['entry_id']}，从下一次投递起填表 agent 会学这一条"
    elif done["recorded"] == "rejected" and done["why"] == "contact":
        message = "收不进去：定稿里有联系方式（读回时已经打码）；可以选“不收”或“我改一下再收”，系统不会自己改字"
    elif done["recorded"] == "rejected":
        message = f"收不进去：加上这一条有 {done['size']} 字符，上限 {done['max']}；可以选“不收”或“我改一下再收”"
    else:
        message = said[done["recorded"]]
    remaining = pairs_store.questions(updated, ask_reason_above=limits.pairs.ask_reason_above, bank=bank is not None)
    return {"question_id": question_id, **done, "message": message, "questions": remaining}
