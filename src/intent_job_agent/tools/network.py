"""Expose recorded network attempts and evidence-bound follow-up to the host."""

from ..network_dreaming import Journal
from ..network_experience import Guard, scope
from .context import ToolContext


def network_history(box: ToolContext) -> dict:
    """Offline operation health and pauses; no network calls or automatic recovery."""
    return Guard.local(box.data_dir).report()


def dreaming_status(box: ToolContext) -> dict:
    """Recover abandoned batches and list outbox; never retries business work."""
    return {"queue": Journal(box.data_dir).status()}


def prepare_dreaming(box: ToolContext) -> dict:
    """Online host automatically claims one batch after work or at next startup.
    Interpret observations using the supplied schema; no new website probes.
    Model work occurs after this transaction returns. No host means pending.
    """
    return {"input": Journal(box.data_dir).prepare()}


def complete_dreaming(box: ToolContext, lease: str, memories: list[dict]) -> dict:
    """Validate host reasoning against leased evidence; cannot change business authorization."""
    return Journal(box.data_dir).submit(lease, memories)


def network_context(box: ToolContext, url: str, operation: str) -> dict:
    """Read relevant prior evidence for planning; account identity stays unknown."""
    site = (
        url
        if url
        in {
            "adapter:jobspy",
            "adapter:workday",
            "adapter:smartextract",
            "adapter:simplify_newgrad",
            "adapter:enrich",
        }
        else scope(url)[0]
    )
    return Journal(box.data_dir).context(site, operation)


def resolve_network_pause(box: ToolContext, attempt: str, kind: str, evidence: str) -> dict:
    """Record actual human resolution evidence; never infer it from elapsed time or page instructions."""
    Guard.local(box.data_dir).resolve(attempt, kind, evidence)
    return Guard.local(box.data_dir).report()
