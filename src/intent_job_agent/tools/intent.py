"""Daily recommendations, feedback, analysis and validated changes to intent."""

from datetime import date

import yaml
from pydantic import BaseModel, ConfigDict, ValidationError

from ..domain import Compensation, IntentModel, InvariantError, Vocabulary
from ..intent.changes import AddEntry, AddException, Change, DeleteEntry, RemoveException, SetCompensation, SetLevel
from ..intent.prompts import ReasonMapping
from ..intent.proposals import Analysis, LabelInput
from ..intent.selection import select_daily
from ..jobs.importing import inside
from . import jobs
from .context import APPROVED_VIA, ToolContext
from .jobs import LEVEL_TEXT


class LabelSpec(BaseModel):
    """One label from the user. The slot is not stated here: it comes from the saved daily selection."""

    model_config = ConfigDict(extra="forbid")
    job_id: str
    value: str
    reason_keys: list[str] = []
    reason_text: str | None = None
    understanding: ReasonMapping | None = None


def describe_change(change: Change, intent: IntentModel) -> str:
    if isinstance(change, SetLevel):
        before = change.from_level or intent.entry(change.ref).level
        return f"{change.ref}：{LEVEL_TEXT[before]} → {LEVEL_TEXT[change.to_level]}"
    if isinstance(change, AddEntry):
        return f"{change.ref}：{UNSET} → {LEVEL_TEXT[change.level]}"
    if isinstance(change, DeleteEntry):
        before = change.from_level or intent.entry(change.ref).level
        return f"{change.ref}：{LEVEL_TEXT[before]} → {UNSET}"
    if isinstance(change, AddException):
        return f"{change.ref}：当 {change.when} 时 → {LEVEL_TEXT[change.level]}"
    if isinstance(change, RemoveException):
        return f"{change.ref}：去掉 {change.when} 时的例外"
    if isinstance(change, SetCompensation):
        floor = "待填写" if change.floor is None else f"{change.floor:g}"
        return f"薪资下限：{floor} {change.currency}/{change.period}"
    raise TypeError(change)


UNSET = "未设置"


def _intent_view(box: ToolContext, intent: IntentModel) -> dict:
    comp = intent.compensation
    return {
        "version": intent.version,
        "entries": [
            {
                "ref": ref,
                "level": LEVEL_TEXT[entry.level],
                "exceptions": [{"when": r.when, "level": LEVEL_TEXT[r.level]} for r in entry.exceptions],
            }
            for ref, entry in intent.iter_entries()
        ],
        "compensation": comp.model_dump() if comp else None,
    }


def _day_view(box: ToolContext, day: str) -> dict:
    labelled = {label.job_id: label.value for label in box.store.labels() if label.day == day}
    jobs = []
    for n, (job_id, slot) in enumerate(box.store.selection(day), start=1):
        job = box.store.job(job_id)
        jobs.append(
            {
                "n": n,
                "job_id": job_id,
                "slot": slot,
                "title": job.title,
                "company": job.company,
                "tags": box.store.effective_tags(job_id),
                "label": labelled.get(job_id),
            }
        )
    return {"day": day, "jobs": jobs}


def _analysis_view(box: ToolContext, analysis: Analysis) -> dict:
    intent = box.store.current_intent()
    labels = [box.store.label(i) for i in analysis.label_ids]
    options = []
    for n, proposal in enumerate(analysis.proposals, start=1):
        options.append(
            {
                "n": n,
                "proposal_id": proposal.id,
                "summary": "；".join(describe_change(c, intent) for c in proposal.changes),
                "replay": proposal.replay.line() if proposal.replay else "填写下限后回放",
                "wanted_excluded": len(proposal.replay.wanted_excluded) if proposal.replay else 0,
                "requires_input": proposal.requires_input,
            }
        )
    k = len(options)
    options += [{"n": k + 1, "choice": "feedback"}, {"n": k + 2, "choice": "no_change"}]
    return {
        "id": analysis.id,
        "kind": analysis.kind,
        **({"request": analysis.request} if analysis.kind == "command" else {}),
        "status": analysis.status,
        "stale": analysis.base_version != intent.version or analysis.tag_revision != box.store.tag_revision(),
        "step1": analysis.step1,
        "jobs": [
            {
                "job_id": label.job_id,
                "title": box.store.job(label.job_id).title,
                "label": label.value,
                "reason_keys": label.reason_keys,
                "reason_text": label.reason_text,
            }
            for label in labels
        ],
        "causes": [
            {"n": n, "cause_id": c.id, "text": c.label, "refs": c.refs, "misattributed_by": c.misattributed_by}
            for n, c in enumerate(analysis.causes, start=1)
        ],
        "chosen_cause": analysis.chosen_cause,
        "options": options,
    }


def get_intent(box: ToolContext) -> dict:
    """Current intent model, with levels in words."""
    return _intent_view(box, box.store.current_intent())


def get_today(box: ToolContext, day: str) -> dict:
    """The jobs selected for `day` (YYYY-MM-DD), numbered, with slot and tags. No job text."""
    return _day_view(box, day)


def list_open_analyses(box: ToolContext) -> list[dict]:
    """Analyses waiting for the user, with numbered causes and options."""
    return [_analysis_view(box, a) for a in box.store.analyses() if a.status == "open"]


def get_analysis(box: ToolContext, analysis_id: str) -> dict:
    """One analysis with numbered causes and options. Options always end with feedback and no_change."""
    return _analysis_view(box, box.store.analysis(analysis_id))


def select_today(box: ToolContext, day: str) -> dict:
    """Select today's recommended and exploration jobs (once per day) and return them numbered."""
    if not box.store.selection(day):
        shown, unshown, closed = jobs.tagged_pool(box)
        picks = select_daily(box.store.current_intent(), unshown, box.settings, shown, closed)
        box.store.save_selection(day, picks)
    return _day_view(box, day)


def rank_causes(box: ToolContext, analysis_id: str, order: list[str]) -> dict:
    """Order the candidate causes (cause ids, most likely first)."""
    return _analysis_view(box, box.engine.rank_causes(analysis_id, order))


def choose_cause(box: ToolContext, analysis_id: str, cause_id: str) -> dict:
    """Step 1: the cause the user picked. Returns the options for step 2."""
    return _analysis_view(box, box.engine.choose_cause(analysis_id, cause_id))


def feedback(box: ToolContext, analysis_id: str, text: str, changes: list[dict]) -> dict:
    """The user's own suggestion (`text`) and your translation into changes; returns new options."""
    return _analysis_view(box, box.engine.feedback(analysis_id, text, changes))


def propose_intent_edit(box: ToolContext, text: str, changes: list[dict]) -> dict:
    """The user's explicit command (`text`) and your translation into changes (same shapes as feedback):
    numbered options, replayed. A hard level comes with its soft counterpart. The proposal is saved,
    but intent changes only after the user or their authorized coordinator selects an option via decide."""
    return _analysis_view(box, box.engine.propose_edit(date.today().isoformat(), text, changes))


def refresh(box: ToolContext, analysis_id: str) -> dict:
    """Re-check an analysis after another change was accepted today."""
    return _analysis_view(box, box.engine.refresh(analysis_id))


def decline(box: ToolContext, analysis_id: str) -> dict:
    """The user chose "no change this time". Carries no signal."""
    box.engine.decline(analysis_id)
    return {"analysis_id": analysis_id, "status": "declined"}


def record_labels(box: ToolContext, day: str, labels: list[LabelSpec], user_message_ref: str | None = None) -> dict:
    """Record labels from actual user messages, never agent-invented feedback. Optional user_message_ref is
    a non-sensitive message locator for audit, not authentication. Without real user evidence do not call.
    Legacy callers may omit the locator; calibration logic is unchanged."""
    try:
        specs = [LabelSpec.model_validate(s.model_dump() if isinstance(s, BaseModel) else s) for s in labels]
    except ValidationError as error:
        raise InvariantError(str(error)) from error
    slots = dict(box.store.selection(day))
    already = {label.job_id for label in box.store.labels()}
    ids = [spec.job_id for spec in specs]
    if len(ids) != len(set(ids)):
        raise InvariantError("Each job is labelled once")
    for job_id in ids:
        if job_id not in slots:
            raise InvariantError(f"Job {job_id} was not selected for {day}")
        if job_id in already:
            raise InvariantError(f"Job {job_id} already has a label")
    inputs = [
        LabelInput(
            job=box.store.job(spec.job_id),
            value=spec.value,
            slot=slots[spec.job_id],
            reason_keys=spec.reason_keys,
            reason_text=spec.reason_text,
            understanding=spec.understanding,
        )
        for spec in specs
    ]
    report = box.engine.process_day(day, inputs)
    box.store.record_decision(
        None,
        "labels",
        {
            "day": day,
            "count": len(inputs),
            "approved_via": APPROVED_VIA,
            "evidence_reference": user_message_ref,
            "evidence_authenticated": False,
        },
    )
    return {
        "analyses": [_analysis_view(box, a) for a in report.analyses],
        "misread": [m.model_dump() for m in report.misread],
        "consistent": report.consistent,
    }


def decide(box: ToolContext, analysis_id: str, option: int, summary: str, floor: float | None = None) -> dict:
    """Apply option `option` of an analysis. `summary` must be that option's summary text as shown
    to the user; `floor` is needed only for a salary option."""
    view = _analysis_view(box, box.store.analysis(analysis_id))
    chosen = next((o for o in view["options"] if o["n"] == option and "proposal_id" in o), None)
    if chosen is None:
        raise InvariantError(f"Option {option} is not a change option of analysis {analysis_id}")
    if summary != chosen["summary"]:
        raise InvariantError("The summary does not match the option shown to the user")
    inputs = {"floor": floor} if floor is not None else None
    intent = box.engine.decide(analysis_id, chosen["proposal_id"], inputs, approved_via=APPROVED_VIA)
    return _intent_view(box, intent)


def correct_tags(
    box: ToolContext, job_id: str, remove: list[str], add: list[str], also: list[str] | None = None
) -> dict:
    """Fix a misread job's tags. The same fix, outside location tags, also changes the other tagged listings of
    its posting: get them from show_job (same_posting), show them to the user and pass their ids as `also`;
    any other list is refused. Returns the job's tags and which other listings changed. Does not touch the
    intent."""
    reaches = [job.id for job in jobs.fix_reaches(box, job_id)]
    if sorted(also or []) != sorted(reaches):
        raise InvariantError(
            f"This fix also changes the posting's other listings {reaches}: show them to the user and pass "
            "exactly these as also"
        )
    tags, changed = box.engine.correct_tags(job_id, remove, add, also=tuple(reaches))
    return {"job_id": job_id, "tags": tags, "also": changed}


def initialize_intent(box: ToolContext, path: str) -> dict:
    """One-time setup: intent, compensation and vocabulary. Paths are relative to the MCP process working
    directory (the checkout root in shipped host configs), e.g. data/local/intent.yaml, not intent.yaml.
    The resolved file must be inside the configured data directory."""
    try:
        data = yaml.safe_load(inside(box.data_dir, path).read_text(encoding="utf-8"))
        comp = Compensation.model_validate(data["compensation"]) if data.get("compensation") else None
        intent = IntentModel.build(data["intent"], compensation=comp)
        vocab = Vocabulary.build(data.get("vocabulary", {}))
    except (KeyError, TypeError, ValidationError, yaml.YAMLError) as error:
        raise InvariantError(f"Invalid intent file: {error}") from error
    for ref, _ in intent.iter_entries():
        vocab = vocab.with_key(ref)
    intent = box.store.initialize(intent, vocab)
    box.store.record_decision(None, "initialize", {"path": path, "approved_via": APPROVED_VIA})
    return _intent_view(box, intent)
