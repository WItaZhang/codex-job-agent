"""Synthetic selection and question handoff for a temporary application scope."""

from tests.apply.fakes import DAY, add_jobs
from tests.materials.checkout import configure, switch

MLE = {"require": ["role.ml_engineering", "location.us"]}

QUESTION = {
    "job_id": "j00",
    "resume_id": "general_mle",
    "question": "Why this role?",
    "kind": "why_role",
    "max_chars": 80,
    "ai_allowed": True,
}


def codes(view):
    return {issue["code"] for issue in view["blockers"]}


def scoped(box, *, clear=True):
    add_jobs(box, ["Synthetic Alpha", "Stripe", "Synthetic Gamma"])
    switch(box, "on")
    if clear:
        configure(box, pending_facts=[])
    return box.build_apply_list(day=DAY, criteria={**MLE, "max_jobs": 2}, limit=1)
