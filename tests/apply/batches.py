"""Synthetic batches with and without pre-written applicant materials."""

import pytest

from tests.apply.fakes import DAY, add_jobs, application_box, write_applicant, write_letters


@pytest.fixture
def applicant_box(tmp_path):
    box = application_box(tmp_path)
    write_applicant(box.data_dir)
    return box


@pytest.fixture
def silent_box(tmp_path):
    box = application_box(tmp_path)
    box.notifier = lambda title, body: None
    return box


COMPANIES = ["Co0", "Co1", "Co2", "Co3", "Co4", "Stripe, Inc.", "Acme", "Beta"]


def ready(box, companies=COMPANIES):
    jobs = add_jobs(box, companies)
    write_letters(box, jobs)
    return jobs


def direct(box):
    """The specs ApplyPilot ran itself (not through the form-fill module)."""
    through_form_fill = {id(spec) for spec, _ in box.form_fill_runner.fills}
    return [spec for spec in box.apply_runner.calls if id(spec) not in through_form_fill]


BATCH_COMPANIES = [f"Co{n}" for n in range(10)] + [
    "Stripe, Inc.",
    "Acme",
    "Beta",
]  # 1-5 review; 11 careful; rest submit


def batch_of(box):
    write_applicant(box.data_dir)
    jobs = add_jobs(box, BATCH_COMPANIES)
    write_letters(box, jobs)
    return box.prepare_apply_batch(DAY)
