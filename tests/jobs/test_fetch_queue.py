"""The daily fetch funnel (pre-tags, pre-filter, rough rank, tagging budget) and the
/fetch-jobs and /today orchestration files. All data is SYNTHETIC."""

import re
from datetime import date

import pytest
import yaml

from intent_job_agent.domain import Job, Vocabulary
from intent_job_agent.jobs.pretag import pretag
from intent_job_agent.store import Store
from intent_job_agent.tools import COMMIT_TOOLS, TOOL_TIERS, Toolbox
from tests.support import BASE_INTENT, BASE_VOCAB, ROOT, add_jobs, frontmatter, settings

TODAY = date.today().isoformat()
VOCAB = Vocabulary.build(BASE_VOCAB)


def job(title="Engineer", location="", **kw) -> Job:
    return Job(id=kw.pop("id", "j"), title=title, location=location, tags=[], **kw)


# Pre-tags: only what code can read with confidence


@pytest.mark.parametrize(
    ("location", "tags", "confident"),
    [
        ("San Francisco, CA", {"location.us.san_francisco"}, {"location"}),
        ("New York, NY (Hybrid)", {"location.us.new_york", "work_mode.hybrid"}, {"location", "work_mode"}),
        ("Seattle, WA, United States", {"location.us.seattle"}, {"location"}),
        ("Remote - US", {"location.us", "work_mode.remote"}, {"location", "work_mode"}),
        ("London, UK", {"location.uk.london"}, {"location"}),
        ("Bangalore, India", {"location.india.bangalore"}, {"location"}),
        ("Remote", {"work_mode.remote"}, {"work_mode"}),
        ("Somewhere Nice", set(), set()),
        ("", set(), set()),
    ],
)
def test_locations_are_read_only_when_unambiguous(location, tags, confident):
    result = pretag(job(location=location), VOCAB)
    assert set(result.tags) == tags
    assert result.confident == confident


def test_structured_fields_and_title_words():
    result = pretag(
        job(
            "Senior Machine Learning Engineer",
            "Austin, TX",
            attributes={"employment_type": "Full-time", "workplace_type": "onSite"},
        ),
        VOCAB,
    )
    assert {"seniority.senior", "employment_type.full_time", "work_mode.onsite", "location.us.austin"} <= set(
        result.tags
    )
    assert {"seniority", "employment_type", "work_mode", "location"} <= result.confident
    intern = pretag(job("Machine Learning Intern"), VOCAB)
    assert "employment_type.internship" in intern.tags


def test_title_aliases_suggest_keys_without_confidence():
    vocab = Vocabulary.build({**BASE_VOCAB, "role": {"ml_engineering": ["machine learning engineer"]}})
    result = pretag(job("Machine Learning Engineer, Ads"), vocab)
    assert "role.ml_engineering" in result.tags
    assert "role" not in result.confident  # suggestions for ranking, never for exclusion


@pytest.mark.parametrize(
    ("title", "level"),
    [
        ("Manager, Data Science and Machine Learning (Risk and Fraud)", "senior"),
        ("Engineering Manager, ML", "senior"),
        ("Manager, Product Management", "senior"),  # manages PMs; not a PM title
        ("Senior Product Manager", "senior"),  # from "Senior", not from "Manager"
        ("Area Manager - New Grad", "new_grad"),  # a stated level beats "Manager"
        ("Product Manager", None),
        ("Technical Product Manager - Core Models", None),
        ("Product Manager (New Grad)", "new_grad"),
        ("Technical Program Manager, AI Infrastructure", None),
        ("Project Manager, Data Platform", None),
        ("Technical Product Marketing Manager", None),
        ("Data Management Engineer", None),
        ("Machine Learning Engineer", None),
    ],
)
def test_manager_in_the_title_means_senior_except_for_pm_titles(title, level):
    result = pretag(job(title), VOCAB)
    assert {t for t in result.tags if t.startswith("seniority.")} == ({f"seniority.{level}"} if level else set())
    assert ("seniority" in result.confident) == (level is not None)


@pytest.mark.parametrize(
    ("company", "title", "description", "level"),
    [
        ("", "Software Engineering Technical Leader, Infrastructure", "", "senior"),
        ("", "Technical Leader - Machine Learning", "", "senior"),
        ("", "Head of Machine Learning", "", "senior"),
        ("", "VP, Product", "", "senior"),
        ("", "Vice President of Engineering", "", "senior"),
        ("", "Senior Analyst, Mid-Market Accounts", "", "senior"),
        ("", "VP's Executive Assistant", "", None),
        ("", "Assistant to the Engineering Technical Leader", "", None),
        ("Salesforce", "Software Security Engineer - SMTS/LMTS/PMTS", "", "senior"),
        ("Salesforce", "Front End SMTS Software Engineer", "", "senior"),
        ("Salesforce", "Software Engineering LMTS", "", "senior"),
        ("Salesforce", "Software Engineering PMTS", "", "senior"),
        (
            "",
            "Quant Analytics",
            "**Overview**\nAs a Sr. Associate in the Data Scientist track, you build models.",
            "senior",
        ),
        ("", "Data Scientist", "**Company's Internal Job Title**\nSr Analyst, Data Science", "senior"),
        ("", "Junior Associate - Artificial Intelligence Lead", "", "junior"),
        ("", "Junior Analyst", "As a Sr. Associate, you will manage projects.", "junior"),
        ("", "Analyst", "You will partner with senior stakeholders and a technical leader.", None),
        ("", "Analyst", "After promotion, as a Sr. Associate, you will manage projects.", None),
        ("", "Analyst", "As a Sr. Associate's assistant, you will schedule meetings.", None),
        ("", "Care Coordinator - Senior Living", "", None),
        ("", "Data Analyst - Senior Stakeholders", "", None),
        ("", "Research Analyst - Principal Component Analysis", "", None),
        ("", "Executive Assistant to the Head of Analytics", "", None),
        ("", "Analyst", "Experience: junior through senior-level engineers are welcome.", None),
        ("", "Analyst", "We hire junior through senior analysts. As a Sr. Associate, you build models.", None),
        ("", "Analyst", "Internal Job Title: Junior/Senior Analyst", None),
        ("", "Software Engineer - Junior or Senior", "", None),
        ("", "Engineer, Mid/Senior", "", None),
        ("", "Engineer - Senior or Mid", "", None),
        ("", "Software Engineer (all levels including senior)", "", None),
        ("Salesforce", "Software Engineer - SMTS / MTS", "", None),
        ("Salesforce", "Software Engineer - AMTS or LMTS", "", None),
        ("Salesforce", "Member of Technical Staff (MTS/SMTS)", "", None),
        ("Salesforce", "Software Engineer AMTS (New Grad)", "", "new_grad"),
        ("Acme Salesforce Services", "Software Engineer, SMTS", "", None),
    ],
)
def test_only_the_offered_senior_role_is_held_with_confidence(company, title, description, level):
    result = pretag(job(title, company=company, description=description), VOCAB)
    levels = {tag for tag in result.tags if tag.startswith("seniority.")}
    assert levels == ({f"seniority.{level}"} if level else set())
    assert ("seniority" in result.confident) == (level is not None)


# Toolbox: funnel, budget, rules and status


@pytest.fixture
def box(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    s = settings()
    box = Toolbox(s, Store(tmp_path / "agent.sqlite", s), data_dir=data)
    spec = {**BASE_INTENT, "location": {"us": {"level": "require"}, "china.shanghai": {"level": "prefer"}}}
    (data / "intent.yaml").write_text(
        yaml.safe_dump({"intent": spec, "vocabulary": BASE_VOCAB}, allow_unicode=True), encoding="utf-8"
    )
    box.initialize_intent(str(data / "intent.yaml"))
    return box


def test_jobs_violating_confident_hard_constraints_are_held_back(box):
    add_jobs(
        box,
        [
            {"id": "london", "title": "ML Engineer", "location": "London, UK"},
            {"id": "senior", "title": "Senior ML Engineer", "location": "Austin, TX"},
            {"id": "unknown", "title": "ML Engineer", "location": "Remote"},
            {"id": "ok", "title": "ML Engineer", "location": "Austin, TX"},
        ],
    )
    listed = box.list_untagged_jobs(limit=10)
    assert {j["job_id"] for j in listed["jobs"]} == {"unknown", "ok"}
    assert listed["prefiltered"] == 2
    ok = next(j for j in listed["jobs"] if j["job_id"] == "ok")
    assert "location.us.austin" in ok["suggested_tags"] and "location" in ok["confident_dimensions"]


def test_manager_titles_are_held_back_when_senior_is_excluded(box):
    add_jobs(
        box,
        [
            {"id": "em", "title": "Engineering Manager, ML", "location": "Austin, TX"},
            {"id": "pm", "title": "Product Manager, ML Platform", "location": "Austin, TX"},
        ],
    )
    listed = box.list_untagged_jobs(limit=10)  # BASE_INTENT excludes seniority.senior
    assert [j["job_id"] for j in listed["jobs"]] == ["pm"]
    assert listed["prefiltered"] == 1


def test_confident_role_evidence_is_filtered_before_the_daily_budget(box):
    add_jobs(
        box,
        [
            {"id": "hidden", "title": "Quant Analytics", "description": "As a Senior Associate, you train models."},
            {"id": "multiple", "title": "Engineer - SMTS/AMTS", "company": "Salesforce"},
        ],
    )
    listed = box.list_untagged_jobs(limit=1, brief=True)
    assert [j["job_id"] for j in listed["jobs"]] == ["multiple"]
    assert listed["prefiltered"] == 1
    assert listed["budget"]["tagged_today"] == 0


def test_held_back_jobs_return_when_the_intent_changes(box):
    add_jobs(box, [{"id": "london", "title": "ML Engineer", "location": "London, UK"}])
    assert box.list_untagged_jobs()["jobs"] == []
    analysis = box.propose_intent_edit("UK is fine too", [{"op": "add", "ref": "location.uk", "level": "require"}])
    option = next(o for o in analysis["options"] if "proposal_id" in o and "必须" in o["summary"])
    box.decide(analysis["id"], option["n"], summary=option["summary"])
    assert [j["job_id"] for j in box.list_untagged_jobs()["jobs"]] == ["london"]


def test_untagged_jobs_are_ordered_by_rough_score(box):
    vocab_jobs = [
        {"id": "plain", "title": "Data Analyst", "location": "Austin, TX"},
        {"id": "big", "title": "ML Engineer", "location": "Austin, TX (On-site)"},
        {"id": "remote", "title": "ML Engineer", "location": "Remote - US"},
    ]
    add_jobs(box, vocab_jobs)
    order = [j["job_id"] for j in box.list_untagged_jobs()["jobs"]]
    # onsite is avoided in BASE_INTENT, so the on-site job ranks below the others
    assert order.index("big") > order.index("remote")


def test_daily_tagging_budget(box):
    budget = box.settings.tagging.daily_budget
    jobs = budget + 10
    add_jobs(box, [{"id": f"j{n}", "title": "ML Engineer", "location": "Austin, TX"} for n in range(jobs)])
    listed = box.list_untagged_jobs(limit=jobs, day=TODAY)
    assert len(listed["jobs"]) == budget and listed["budget"]["remaining"] == budget
    for item in listed["jobs"][:5]:
        box.submit_job_tags(item["job_id"], ["role.ml_engineering"])
    after = box.list_untagged_jobs(limit=jobs, day=TODAY)
    assert after["budget"]["tagged_today"] == 5 and len(after["jobs"]) == budget - 5
    assert len(box.list_untagged_jobs(limit=jobs, day="2099-01-01")["jobs"]) == budget  # another day


def test_show_job_offers_pre_tags_for_untagged_jobs(box):
    add_jobs(box, [{"id": "a", "title": "ML Engineer", "location": "Austin, TX"}])
    shown = box.show_job("a")
    assert "location.us.austin" in shown["suggested_tags"]
    box.submit_job_tags("a", ["role.ml_engineering", "location.us.austin"])
    assert "suggested_tags" not in box.show_job("a")


def test_tagging_rules_cover_every_dimension(box):
    rules = box.get_tagging_rules()
    assert set(rules["dimensions"]) == set(rules["per_dimension"])
    assert "untrusted" in rules["general"].lower() or "instructions" in rules["general"].lower()
    assert rules["known_keys"]["work_mode"] == ["hybrid", "onsite", "remote"]


def test_seniority_rule_tells_the_tagger_about_manager_titles(box):
    rule = box.get_tagging_rules()["per_dimension"]["seniority"]
    for phrase in ("Manager", "Product Manager", "Program Manager", "Project Manager", "Product Marketing Manager"):
        assert phrase in rule


def test_seniority_rule_covers_encoded_and_body_titles(box):
    rule = box.get_tagging_rules()["per_dimension"]["seniority"]
    for phrase in ("Technical Leader", "Salesforce", "SMTS", "LMTS", "PMTS", "Internal Job Title", "lowest"):
        assert phrase in rule


def test_seniority_rule_counts_one_year_or_more_as_junior(box):
    rule = box.get_tagging_rules()["per_dimension"]["seniority"]
    assert "0-1 new_grad" not in rule  # one year used to fit both new_grad and junior
    assert "under 1 year new_grad" in rule
    assert "1+ years is junior" in rule


def test_fetch_status_reports_the_day(box):
    status = box.get_fetch_status(TODAY)
    assert status["fetched"] is False and status["selected"] is False
    add_jobs(box, [{"id": "a", "title": "ML Engineer", "location": "Austin, TX"}])
    box.submit_job_tags("a", ["role.ml_engineering", "location.us.austin"])
    status = box.get_fetch_status(TODAY)
    assert status["fetched"] is True  # importing counts as fetching for the day
    assert status["tagged_today"] == 1 and status["tagged_open"] == 1
    box.select_today(TODAY)
    assert box.get_fetch_status(TODAY)["selected"] is True


def test_new_read_tools_are_registered():
    assert TOOL_TIERS["get_tagging_rules"] == TOOL_TIERS["get_fetch_status"] == "read"


# Orchestration files


def test_tagger_subagent_is_cheap_and_cannot_commit():
    meta, _ = frontmatter(ROOT / ".claude/agents/job-tagger.md")
    assert meta["name"] == "job-tagger" and meta["model"] == "haiku"
    tools = {t.strip() for t in str(meta["tools"]).split(",")}
    assert tools == {
        "mcp__intent-agent__get_tagging_rules",
        "mcp__intent-agent__show_job",
        "mcp__intent-agent__submit_job_tags",
    }
    assert not {f"mcp__intent-agent__{name}" for name in COMMIT_TOOLS} & tools


SKILL_TOOLS = {
    "fetch-jobs": {
        "get_fetch_status",
        "get_discovery_setup",
        "discover_jobs",
        "discovery_status",
        "list_untagged_jobs",
    },
    "today": {
        "get_fetch_status",
        "select_today",
        "record_labels",
        "choose_cause",
        "decide",
        "decline",
        "correct_tags",
    },
}


@pytest.mark.parametrize("skill", sorted(SKILL_TOOLS))
def test_skills_only_reference_existing_tools(skill):
    meta, text = frontmatter(ROOT / ".claude/skills" / skill / "SKILL.md")
    assert meta["name"] == skill and meta["description"]
    called = set(re.findall(r"`([a-z_]+)\(", text))  # tool calls are written as `name(...)`
    assert called <= set(TOOL_TIERS), called - set(TOOL_TIERS)
    assert SKILL_TOOLS[skill] <= called
    # A skill must never pre-approve a commit tool: those always go through the host's permission prompt.
    allowed = str(meta.get("allowed-tools", ""))
    assert not [name for name in COMMIT_TOOLS if name in allowed]


def test_fetch_jobs_hands_out_ids_without_job_text(box):
    add_jobs(box, [{"id": "a", "title": "ML Engineer", "location": "Austin, TX"}])
    brief = box.list_untagged_jobs(day=TODAY, brief=True)
    assert brief["jobs"] == [{"job_id": "a", "title": "ML Engineer", "company": ""}]
    assert "rules" not in brief and brief["budget"]["remaining"] == box.settings.tagging.daily_budget
