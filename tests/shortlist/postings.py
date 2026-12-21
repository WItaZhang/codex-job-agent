"""Synthetic cross-board listings, duplicates and ranked selections."""

import yaml

from intent_job_agent.domain import IntentModel, Job, Label
from intent_job_agent.intent.selection import select_daily
from tests.support import BASE_INTENT, ROOT, settings

FIXTURE = yaml.safe_load((ROOT / "tests/fixtures/duplicates.yaml").read_text(encoding="utf-8"))

assert FIXTURE["synthetic"] is True

LISTINGS = {item["id"]: item for item in FIXTURE["listings"] + FIXTURE["ambiguous"]}

POSTINGS = {frozenset(ids) for ids in FIXTURE["postings"]}

DAILY_LISTINGS = {item["id"]: item for item in FIXTURE["daily_listings"]}
DAILY_POSTINGS = {frozenset(ids) for ids in FIXTURE["daily_postings"]}

DAY1, DAY2, DAY3 = "2026-10-14", "2026-10-15", "2026-10-16"


def label(box, job_id, value, day=DAY1) -> None:
    box.store.add_label(Label(id=f"label-{job_id}", job_id=job_id, day=day, slot="recommended", value=value))


def text(item: dict) -> str:
    if "raw" in item:  # what a board stored instead of a text
        return item["raw"]
    body = "\n\n".join(FIXTURE["paragraphs"][name] for name in item["text"])
    if "cut" in item:  # a board that shows only the start of the posting
        body = " ".join(body.split()[: item["cut"]])
    if "heading" in item:
        body = f"{item['heading']}\n{body}"
    return f"{body}\n\n{item['append']}" if "append" in item else body


def job(job_id: str, **update) -> Job:
    """The listing with its places as location tags (the rule reads cities from the tags)."""
    item = LISTINGS[job_id] if job_id in LISTINGS else DAILY_LISTINGS[job_id]
    tags = item["tags"] if "tags" in item else [f"location.{place}" for place in item["places"]]
    attributes = {"application_url": item["application_url"]} if "application_url" in item else {}
    fields = {field: item.get(field, "") for field in ("source", "board", "company", "title", "location", "url")}
    listing = Job(id=job_id, tags=tags, description=text(item), attributes=attributes, **fields)
    return listing.model_copy(update=update) if update else listing


def add(box, *job_ids) -> None:
    for job_id in job_ids:
        box.store.add_job(job(job_id))
        places = [f"location.{place}" for place in LISTINGS[job_id]["places"]]
        box.store.set_job_tags(job_id, ["role.ml_engineering", *places])


INTENT = IntentModel.build({**BASE_INTENT, "location": {"us": {"level": "require"}}})
TOP = ["role.ml_engineering", "specialty.ai_infra", "tech_stack.python", "company_type.startup_growth"]  # 6 points


def scored(job_id: str, tags: list[str]) -> Job:
    """A listing from the fixture with tags that set its rank (and its places from the fixture)."""
    found = job(job_id)
    places = [tag for tag in found.tags if tag.startswith("location.")]
    return found.model_copy(update={"tags": [*tags, *places]})


def fillers(n: int, points=("role.ml_engineering",)) -> list[Job]:
    """Distinct postings: unique companies and titles, no text."""
    return [
        Job(id=f"f{i:02d}", company=f"Filler {i}", title=f"Role {i}", tags=[*points, "location.us.austin"])
        for i in range(n)
    ]


def picks(candidates, shown=(), closed=()) -> list[str]:
    return [job_id for job_id, _ in select_daily(INTENT, candidates, settings(), shown=shown, closed=closed)]
