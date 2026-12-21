"""Public Python and MCP entry points for one server.

Every exposed method is bound here, together with its authority. Workflow
modules are ordinary functions. They share one context, not a global session.
"""

from functools import wraps
from typing import Literal

from .. import materials
from ..network_dreaming import Journal
from . import fetch, intent, jobs, network, shortlist
from .apply import answers, applicants, batch, gates, letters, preflight, resume, standalone, start, status, tailor
from .context import ToolContext
from .intent import LabelSpec as LabelSpec
from .intent import describe_change as describe_change

type Tier = Literal["read", "prepare", "commit"]
TOOL_TIERS: dict[str, Tier] = {}

# A separate allowlist for offline workspaces. Read tier alone does not imply offline safety.
LOCAL_READ_TOOLS = frozenset(
    {
        "get_intent",
        "network_history",
        "dreaming_status",
        "network_context",
        "prepare_dreaming",
        "complete_dreaming",
        "get_today",
        "show_job",
        "get_tagging_rules",
        "get_fetch_status",
        "get_discovery_setup",
        "list_open_analyses",
        "get_analysis",
        "get_apply_setup",
        "get_cover_letter_materials",
        "get_cover_letter_file",
        "get_resume",
        "check_cover_letter",
        "apply_stats",
        "apply_status",
        "form_fill_status",
    }
)


_APPLICATION_ENTRIES = frozenset(
    {
        "prepare_apply_batch",
        "start_applying",
        "prepare_resume",
        "resume_applying",
        "start_form_fill",
        "resume_form_fill",
    }
)


def _tool(tier: Tier):
    def bind(fn):
        name = fn.__name__
        if name in TOOL_TIERS:
            raise ValueError(f"Duplicate tool: {name}")
        TOOL_TIERS[name] = tier

        @wraps(fn)
        def call(self, *args, **kwargs):
            if name not in LOCAL_READ_TOOLS:
                self.settings.require_external(name)
            if name in _APPLICATION_ENTRIES:
                materials.require_clear(self.data_dir / self.settings.apply.applicant_dir)
            if name in {"dreaming_status", "prepare_dreaming", "network_context"}:
                Journal(self.data_dir).sync_store(self.store)
            return fn(self, *args, **kwargs)

        return call

    return bind


_read = _tool("read")
_prepare = _tool("prepare")
_commit = _tool("commit")


class Toolbox(ToolContext):
    """One workspace and one set of live runs. Only these methods are exposed to hosts."""

    # Daily feedback and intent
    get_intent = _read(intent.get_intent)
    get_today = _read(intent.get_today)
    list_open_analyses = _read(intent.list_open_analyses)
    get_analysis = _read(intent.get_analysis)
    select_today = _prepare(intent.select_today)
    rank_causes = _prepare(intent.rank_causes)
    choose_cause = _prepare(intent.choose_cause)
    feedback = _prepare(intent.feedback)
    propose_intent_edit = _prepare(intent.propose_intent_edit)
    refresh = _prepare(intent.refresh)
    decline = _prepare(intent.decline)
    record_labels = _commit(intent.record_labels)
    decide = _commit(intent.decide)
    correct_tags = _commit(intent.correct_tags)
    initialize_intent = _commit(intent.initialize_intent)

    # Discovery and tags
    get_fetch_status = _read(fetch.get_fetch_status)
    get_discovery_setup = _read(fetch.get_discovery_setup)
    import_jobs = _prepare(fetch.import_jobs)
    import_linkedin_alerts = _prepare(fetch.import_linkedin_alerts)
    check_board = _prepare(fetch.check_board)
    fetch_boards = _prepare(fetch.fetch_boards)
    boards_status = _prepare(fetch.boards_status)
    backfill_job_texts = _prepare(fetch.backfill_job_texts)
    discover_jobs = _prepare(fetch.discover_jobs)
    discovery_status = _prepare(fetch.discovery_status)
    show_job = _read(jobs.show_job)
    get_tagging_rules = _read(jobs.get_tagging_rules)
    list_untagged_jobs = _prepare(jobs.list_untagged_jobs)
    submit_job_tags = _prepare(jobs.submit_job_tags)
    list_backfill_jobs = _prepare(jobs.list_backfill_jobs)
    backfill_tags = _prepare(jobs.backfill_tags)

    # Shortlists
    build_apply_list = _prepare(shortlist.build_apply_list)
    mark_applications = _prepare(shortlist.mark_applications)

    # Application materials and eligibility
    get_apply_setup = _read(preflight.get_apply_setup)
    ask_open_question = _prepare(preflight.ask_open_question)
    release_careful_companies = _prepare(applicants.release_careful_companies)
    get_cover_letter_materials = _read(letters.get_cover_letter_materials)
    get_cover_letter_file = _read(letters.get_cover_letter_file)
    get_resume = _read(letters.get_resume)
    check_cover_letter = _read(letters.check_cover_letter)
    save_cover_letter = _prepare(letters.save_cover_letter)
    get_tailor_setup = _read(tailor.get_tailor_setup)
    get_tailor_file = _read(tailor.get_tailor_file)
    get_tailor_run = _read(tailor.get_tailor_run)
    start_tailor_run = _prepare(tailor.start_tailor_run)
    submit_tailor_requirements = _prepare(tailor.submit_tailor_requirements)
    save_tailor_version = _prepare(tailor.save_tailor_version)
    evaluate_tailor_version = _prepare(tailor.evaluate_tailor_version)
    adopt_tailored_resume = _prepare(tailor.adopt_tailored_resume)
    save_tailor_response = _prepare(tailor.save_tailor_response)

    # Batches, status and recovery
    prepare_apply_batch = _prepare(batch.prepare_apply_batch)
    start_applying = _commit(start.start_applying)
    stop_applying = _prepare(status.stop_applying)
    apply_status = _prepare(status.apply_status)
    apply_stats = _read(status.apply_stats)
    prepare_resume = _prepare(resume.prepare_resume)
    resume_applying = _commit(resume.resume_applying)
    gate_reply = _prepare(gates.gate_reply)

    # Fill-only sessions and open answers
    get_form_fill_gate = _read(standalone.get_form_fill_gate)
    resume_form_fill = _commit(standalone.resume_form_fill)
    start_form_fill = _commit(standalone.start_form_fill)
    form_fill_status = _prepare(standalone.form_fill_status)
    open_answer_pairs = _prepare(answers.open_answer_pairs)
    open_answer_choice = _prepare(answers.open_answer_choice)

    # Network history and reflection
    network_history = _read(network.network_history)
    dreaming_status = _read(network.dreaming_status)
    prepare_dreaming = _prepare(network.prepare_dreaming)
    complete_dreaming = _commit(network.complete_dreaming)
    network_context = _read(network.network_context)
    resolve_network_pause = _commit(network.resolve_network_pause)


COMMIT_TOOLS = {name for name, tier in TOOL_TIERS.items() if tier == "commit"}
SCHEDULED_TOOLS = {name for name, tier in TOOL_TIERS.items() if tier == "read"} | {
    "import_jobs",
    "check_board",
    "fetch_boards",
    "boards_status",
    "discover_jobs",
    "backfill_job_texts",
    "discovery_status",
    "list_untagged_jobs",
    "submit_job_tags",
    "select_today",
}
