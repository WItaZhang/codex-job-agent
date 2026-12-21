"""The apply list - who enters, order, why, status, files and the agreement rate.
All data is SYNTHETIC."""

import csv
import json
import re

import pytest

from intent_job_agent.domain import IntentModel, InvariantError, Job, Label, Salary
from intent_job_agent.shortlist.apply_list import agreement
from intent_job_agent.tools import SCHEDULED_TOOLS, TOOL_TIERS
from tests.shortlist.postings import DAY1, DAY2, DAY3, label
from tests.support import BASE_INTENT, ROOT, frontmatter, make_box, settings

US = ["location.us.austin"]


@pytest.fixture
def box(tmp_path):
    return make_box(tmp_path)


def add(box, job_id, tags=None, **kw) -> str:
    """Store a job; tagged unless `tags` is None."""
    box.store.add_job(Job(id=job_id, title=kw.pop("title", f"Synthetic {job_id}"), tags=[], **kw))
    if tags is not None:
        box.store.set_job_tags(job_id, tags)
    return job_id


def edit(box, text, change) -> None:
    """The user's explicit command, confirmed by picking its (only soft) option."""
    view = box.propose_intent_edit(text, [change])
    option = next(o for o in view["options"] if "proposal_id" in o)
    box.decide(view["id"], option["n"], summary=option["summary"])


def ids(result) -> list[str]:
    return [item["job_id"] for item in result["jobs"]]


# Who enters, in what order, and why


def test_who_enters_the_list_and_in_what_order(box):
    add(box, "A", ["role.ml_engineering", *US])  # strong_prefer: recommended
    add(box, "B", ["role.ml_engineering", "location.uk.london"])  # breaks require location.us
    add(box, "C", ["role.ml_engineering", *US])  # recommended, but the user rejected it
    add(box, "D", ["role.data_science", *US])  # below the line, but the user wanted it
    add(box, "E", ["role.ml_engineering", *US], source="greenhouse", board="acme")
    box.store.record_board_snapshot("greenhouse", "acme", [])  # E is gone from its board
    add(box, "F", None, title="ML Engineer")  # not fully tagged yet
    add(box, "G", ["role.ml_engineering", "tech_stack.python", *US])
    add(box, "H", ["role.backend_engineering", *US])
    add(box, "M", ["role.data_science", *US])  # misread only: judged by the intent like any other job
    label(box, "C", "reject")
    label(box, "D", "want")
    label(box, "M", "misread")

    result = box.build_apply_list(DAY1)
    assert ids(result) == ["D", "G", "A", "H"]  # wanted first, then by score
    by_id = {item["job_id"]: item for item in result["jobs"]}
    assert by_id["D"]["why"][0] == "你标了想投" and by_id["D"]["wanted"] is True
    assert by_id["A"]["why"] == ["role.ml_engineering 强烈偏好"] and by_id["A"]["wanted"] is False
    assert by_id["G"]["why"] == ["role.ml_engineering 强烈偏好", "tech_stack.python 偏好"]
    assert all(item["new"] for item in result["jobs"])
    assert result["pending"] == 4 and result["new"] == 4
    assert "score" not in by_id["A"]  # levels in words only


def test_a_superseded_reject_still_keeps_the_job_out(box):
    add(box, "C", ["specialty.recsys", *US])  # no entry: below the line, so the reject agrees
    label(box, "C", "reject")
    edit(box, "推荐算法很想做", {"op": "add", "ref": "specialty.recsys", "level": "strong_prefer"})
    assert box.store.label("label-C").superseded  # the confirmed change broke this label
    assert "C" not in ids(box.build_apply_list(DAY1))


def test_salary_below_the_floor_is_named(tmp_path):
    box = make_box(tmp_path, compensation={"currency": "USD", "period": "year", "floor": 200000})
    low = Salary(currency="USD", period="year", min=120000, max=150000)
    add(box, "S", ["role.ml_engineering", "specialty.ai_infra", "tech_stack.python", *US], salary=low)
    (item,) = box.build_apply_list(DAY1)["jobs"]
    assert item["why"][-1] == "薪资低于下限"


# Status and "new"


def test_status_and_new_marks(box):
    for name in ("A", "G", "K"):
        add(box, name, ["role.ml_engineering", *US])
    first = box.build_apply_list(DAY1)
    assert box.build_apply_list(DAY1)["jobs"] == first["jobs"]  # same day: still new, nothing changes

    box.mark_applications(["A"], "applied")
    box.mark_applications(["G"], "skipped")
    add(box, "N", ["role.ml_engineering", *US])
    second = box.build_apply_list(DAY2)
    assert ids(second) == ["K", "N"]
    assert {item["job_id"]: item["new"] for item in second["jobs"]} == {"K": False, "N": True}

    box.mark_applications(["G"], "pending")  # the user changed their mind
    assert "G" in ids(box.build_apply_list(DAY2))


def test_marking_needs_a_listed_job_and_a_known_status(box):
    add(box, "A", ["role.ml_engineering", *US])
    add(box, "X", ["role.ml_engineering", *US])
    box.build_apply_list(DAY1)
    box.store.add_job(Job(id="never", title="Unlisted", tags=[]))
    with pytest.raises(InvariantError):
        box.mark_applications(["never"], "applied")
    with pytest.raises(InvariantError):
        box.mark_applications(["A"], "interviewing")
    with pytest.raises(InvariantError):  # nothing is changed when one id is wrong
        box.mark_applications(["X", "never"], "applied")
    assert "X" in ids(box.build_apply_list(DAY1))


def test_a_job_the_intent_drops_comes_back_without_new(box):
    add(box, "H", ["role.backend_engineering", *US])
    assert ids(box.build_apply_list(DAY1)) == ["H"]
    edit(
        box,
        "后端不太想做",
        {"op": "set", "ref": "role.backend_engineering", "from_level": "prefer", "to_level": "avoid"},
    )
    assert ids(box.build_apply_list(DAY2)) == []
    edit(
        box,
        "后端其实可以",
        {"op": "set", "ref": "role.backend_engineering", "from_level": "avoid", "to_level": "prefer"},
    )
    (item,) = box.build_apply_list(DAY3)["jobs"]
    assert item["job_id"] == "H" and item["new"] is False


# Agreement rate


class Labels:
    """A label source for the pure agreement function."""

    def __init__(self, labels, jobs):
        self._labels, self._jobs = labels, jobs

    def labels(self):
        return self._labels

    def job(self, job_id):
        return self._jobs[job_id]

    def effective_tags(self, job_id):
        return self._jobs[job_id].tags


def test_agreement_counts_the_last_seven_labelled_days():
    intent = IntentModel.build(BASE_INTENT)
    good = Job(id="good", title="Good", tags=["role.ml_engineering"])  # recommended
    poor = Job(id="poor", title="Poor", tags=["role.data_science"])  # not recommended
    days = ["2026-09-01", "2026-09-02", "2026-09-05", "2026-09-09", "2026-09-10",
            "2026-09-20", "2026-09-21", "2026-09-30", "2026-10-02"]  # fmt: skip
    labels = []

    def add_label(day, job, value, superseded=False):
        labels.append(Label(id=f"l{len(labels)}", job_id=job.id, day=day, slot="recommended", value=value,
                            superseded=superseded))  # fmt: skip

    add_label(days[0], poor, "want")  # outside the window (9 labelled days, gaps included)
    add_label(days[1], good, "reject")  # outside the window
    add_label(days[2], good, "want")  # agrees
    add_label(days[3], poor, "reject")  # agrees
    add_label(days[4], good, "reject")  # disagrees
    add_label(days[5], poor, "want")  # disagrees
    add_label(days[6], poor, "misread")  # not an intent signal
    add_label(days[7], good, "reject", superseded=True)  # outdated: does not count
    add_label(days[8], good, "want")  # agrees
    result = agreement(intent, Labels(labels, {"good": good, "poor": poor}), settings(), 7)
    assert result.days == tuple(days[2:])
    assert (result.want_agree, result.want_total) == (2, 3)
    assert (result.reject_agree, result.reject_total) == (1, 2)
    assert result.text() == "最近 7 个标注日一致率 60%（3/5；想投 2/3，不要 1/2）"


def test_agreement_with_fewer_days_and_with_no_labels(box):
    assert box.build_apply_list(DAY1)["agreement"] == "还没有 label"
    add(box, "A", ["role.ml_engineering", *US])
    label(box, "A", "want", day="2026-10-10")
    assert box.build_apply_list(DAY1)["agreement"] == "最近 1 个标注日一致率 100%（1/1；想投 1/1，不要 0/0）"


# Files, tools and the skill


def test_files_for_the_next_step(box):
    add(box, "A", ["role.ml_engineering", *US], url="https://example.test/a", description="SYNTHETIC secret text")
    result = box.build_apply_list(DAY1)
    folder = box.data_dir / box.settings.apply_list.dir
    assert result["files"] == {
        "json": str(folder / f"{DAY1}.json"),
        "csv": str(folder / f"{DAY1}.csv"),
        "html": str(folder / "ranking.html"),
    }

    doc = json.loads((folder / f"{DAY1}.json").read_text(encoding="utf-8"))
    assert doc["day"] == DAY1 and doc["agreement"] == result["agreement"]
    (item,) = doc["jobs"]
    assert {"n", "job_id", "new", "wanted", "title", "company", "location", "url", "why"} <= set(item)
    assert item["url"] == "https://example.test/a" and item["location"] == "us.austin"

    with (folder / f"{DAY1}.csv").open(encoding="utf-8", newline="") as handle:
        rows = list(csv.DictReader(handle))
    assert rows[0]["job_id"] == "A" and rows[0]["why"] == "role.ml_engineering 强烈偏好"
    for path in folder.iterdir():
        assert "secret" not in path.read_text(encoding="utf-8")  # posting text never goes into the list


def test_posting_text_cannot_become_a_spreadsheet_formula(box):
    add(
        box,
        "A",
        ["role.ml_engineering", *US],
        title='=HYPERLINK("https://evil.test","Apply")',
        company="@corp",
        url="\n=1+2",
    )
    box.build_apply_list(DAY1)
    path = box.data_dir / box.settings.apply_list.dir / f"{DAY1}.csv"
    with path.open(encoding="utf-8-sig", newline="") as handle:
        (row,) = list(csv.DictReader(handle))
    assert row["title"].startswith("'=") and row["company"] == "'@corp"
    assert row["url"] == "'\n=1+2"


def test_partial_export_keeps_last_complete_files_and_no_temp_files(box, monkeypatch):
    add(box, "A", ["role.ml_engineering", *US])
    box.build_apply_list(DAY1)
    folder = box.data_dir / box.settings.apply_list.dir

    def contents():
        return {f.name: f.read_bytes() for f in folder.iterdir()}

    previous = contents()
    add(box, "B", ["role.ml_engineering", *US])

    class BrokenCSV:
        def __init__(self, handle):
            self.handle = handle

        def writerow(self, row):
            self.handle.write("incomplete")
            raise OSError("synthetic disk full")

    monkeypatch.setattr(csv, "writer", BrokenCSV)
    with pytest.raises(OSError, match="disk full"):
        box.build_apply_list(DAY1)
    assert contents() == previous


def test_the_day_must_be_a_date(box):
    with pytest.raises(InvariantError):
        box.build_apply_list("../../escape")


def test_only_the_first_n_are_returned_but_the_files_hold_all(box):
    shown = box.settings.apply_list.shown
    for n in range(shown + 3):
        add(box, f"j{n}", ["role.ml_engineering", *US])
    result = box.build_apply_list(DAY1)
    assert len(result["jobs"]) == shown and result["pending"] == shown + 3
    assert len(box.build_apply_list(DAY1, limit=shown + 3)["jobs"]) == shown + 3
    doc = json.loads((box.data_dir / box.settings.apply_list.dir / f"{DAY1}.json").read_text(encoding="utf-8"))
    assert len(doc["jobs"]) == shown + 3


def test_new_tools_are_prepare_tier_and_marking_is_never_scheduled():
    assert TOOL_TIERS["build_apply_list"] == TOOL_TIERS["mark_applications"] == "prepare"
    assert "mark_applications" not in SCHEDULED_TOOLS


def test_apply_list_skill():
    meta, text = frontmatter(ROOT / ".claude/skills/apply-list/SKILL.md")
    assert meta["name"] == "apply-list" and meta["description"]
    called = set(re.findall(r"`([a-z_]+)\(", text))
    assert called <= set(TOOL_TIERS), called - set(TOOL_TIERS)
    assert {"build_apply_list", "mark_applications"} <= called
    assert "record_labels" not in called  # skipping is not a label
    assert "allowed-tools" not in meta


def test_html_ranks_todays_first_fetches_first_and_each_group_by_score(box, monkeypatch):
    from pathlib import Path

    from bs4 import BeautifulSoup

    def rows_on(day):
        result = box.build_apply_list(day)
        page = BeautifulSoup(Path(result["files"]["html"]).read_text(), "html.parser")
        assert [th.text for th in page.select("thead th")][-2:] == ["已申请", "已过期或放弃"]
        return page.select("tbody tr")

    def snapshot(day, job_ids):
        monkeypatch.setattr("intent_job_agent.store._now", lambda: f"{day}T12:00:00+00:00")
        box.store.record_board_snapshot("greenhouse", "synthetic", job_ids)

    basic = ["role.ml_engineering", *US]
    high = [*basic, "specialty.ai_infra"]
    common = {"company": "Acme", "title": "Synthetic Engineer", "location": "Austin, TX"}
    add(box, "old", high, **common)
    add(box, "unknown", [*basic, "tech_stack.python"])
    snapshot(DAY1, ["old"])
    rows_on(DAY1)
    add(box, "low", basic)
    add(box, "higher", [*basic, "tech_stack.python"])
    add(box, "repost", high, **common)
    snapshot(DAY2, ["old", "repost", "low", "higher"])

    rows = rows_on(DAY2)
    assert [set(json.loads(r["data-ids"])) for r in rows] == [{"higher"}, {"low"}, {"old", "repost"}, {"unknown"}]
    assert [r.select_one("time").text for r in rows] == [DAY2, DAY2, DAY1, "未知"]
    assert all(len(r.select('input[type="checkbox"]')) == 2 for r in rows)
    next_day = rows_on(DAY3)
    assert set(json.loads(next_day[0]["data-ids"])) == {"old", "repost"}
    scores = [float(r.select("td")[1].text) for r in next_day]
    assert scores == sorted(scores, reverse=True)


def test_ranking_fetch_date_uses_original_id_after_relink(box):
    import sqlite3

    from intent_job_agent.shortlist.ranking_html import fetch_days

    stage = box.data_dir / "synthetic.db"
    with sqlite3.connect(stage) as db:
        db.execute("CREATE TABLE jobs (url TEXT, discovered_at TEXT)")
        db.execute("INSERT INTO jobs VALUES ('https://synthetic.test/new', '2026-10-01')")
    box.store.mark_external("https://synthetic.test/new", "old-id", "imported")
    assert fetch_days(box.store, stage) == {"old-id": "2026-10-01"}


def test_browser_rank_and_conversation_number_can_refer_to_different_jobs(box):
    from pathlib import Path

    from bs4 import BeautifulSoup

    add(box, "top-score", ["role.ml_engineering", "specialty.ai_infra", *US], url="https://jobs.example.test/1")
    add(box, "my-pick", ["role.ml_engineering", *US], url="https://jobs.example.test/2")
    label(box, "my-pick", "want")
    listed = box.build_apply_list(DAY1)
    page = BeautifulSoup(Path(listed["files"]["html"]).read_text(), "html.parser")
    assert listed["jobs"][0]["job_id"] == "my-pick"
    assert json.loads(page.select_one("tbody tr")["data-ids"]) == ["top-score"]
    assert "链接" in page.select_one(".note").get_text()
