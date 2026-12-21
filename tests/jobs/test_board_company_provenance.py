"""SYNTHETIC configured-board evidence; offline responses, no websites or private data."""

import json
from types import SimpleNamespace

import pytest

from intent_job_agent.domain import InvariantError
from intent_job_agent.jobs.discovery import fetch_board
from intent_job_agent.tools.apply import applicants
from tests.jobs import boards as scenarios

box = scenarios.box
fake = scenarios.fake

PROVIDERS = ("greenhouse", "lever", "ashby")


def configure(box, fake, provider="greenhouse", company="ZipRecruiter", board="ziprecruiter"):
    factory = {"greenhouse": scenarios.greenhouse_job, "lever": scenarios.lever_job, "ashby": scenarios.ashby_job}
    posting = factory[provider](1)
    # Response-controlled text/metadata must never provide configured-company evidence.
    posting["configured_company"] = posting["company"] = "Forged Employer"
    getattr(fake, provider)[board] = [posting]
    spec = {"provider": provider, "board": board, "company": company}
    scenarios.write_boards(box, [spec])
    return spec


@pytest.mark.parametrize("provider", PROVIDERS)
@pytest.mark.parametrize("company", ["  ZipRecruiter  ", "", "  "])
def test_parser_keeps_only_explicit_configured_company(box, fake, provider, company):
    spec = configure(box, fake, provider, company)
    (job,) = fetch_board(**spec, timeout_seconds=5, client=fake.client())
    assert job.company == (company.strip() or "ziprecruiter")
    assert job.attributes.get("configured_company") == (company.strip() or None)


@pytest.mark.parametrize("provider", PROVIDERS)
@pytest.mark.parametrize("company,protected", [("ZipRecruiter", False), ("", True), ("  ", True)])
def test_configured_board_name_is_identified_but_fallback_is_not(box, fake, provider, company, protected):
    configure(box, fake, provider, company)
    box.fetch_boards(wait=True)
    (job,) = box.store.jobs()
    assert applicants.protected_company(box, job.id, SimpleNamespace(careful_companies=[])) is protected
    assert applicants.protected_company(box, job.id, SimpleNamespace(careful_companies=["ZipRecruiter"]))


@pytest.mark.parametrize("provider", PROVIDERS)
def test_successful_refetch_only_adds_evidence_to_unchanged_legacy_job(box, fake, provider):
    spec = configure(box, fake, provider)
    (fetched,) = fetch_board(**spec, timeout_seconds=5, client=fake.client())
    old = fetched.model_copy(
        update={"description": "SYNTHETIC original text", "attributes": {"legacy": "keep"}, "tags": ["company.old"]}
    )
    box.store.add_job(old)
    box.store.set_job_tags(old.id, old.tags)
    box.store.set_effective_tags(old.id, ["company.corrected"], None)
    box.store.save_selection(scenarios.DAY1, [(old.id, "recommended")])
    box.store.list_applications([old.id], scenarios.DAY1)
    box.store.set_application_status([old.id], "applied")
    box.store.save_apply_batch("old-batch", scenarios.DAY1, {"jobs": [{"job_id": old.id, "mode": "careful"}]})
    applications, batch = box.store.applications(), box.store.apply_batch("old-batch")
    assert "" in applicants.company_names(box, old.id)

    (report,) = box.fetch_boards(wait=True)["boards"]

    assert report["new"] == 0
    assert box.store.job(old.id) == old.model_copy(
        update={"attributes": {"legacy": "keep", "configured_company": "ZipRecruiter"}}
    )
    assert box.store.is_tagged(old.id)
    assert box.store.effective_tags(old.id) == ["company.corrected"]
    assert box.store.selection(scenarios.DAY1)
    assert box.store.applications() == applications
    assert box.store.apply_batch("old-batch") == batch
    assert "" not in applicants.company_names(box, old.id)
    box.fetch_boards(wait=True)
    assert box.store.job(old.id).attributes == {"legacy": "keep", "configured_company": "ZipRecruiter"}


@pytest.mark.parametrize(
    "changed",
    [
        {"company": "Different Employer"},
        {"company": "ziprecruiter"},
        {"url": "https://different.example.test/1"},
        {"source": "lever"},
        {"board": "another-board"},
        {"id": "another-id"},
    ],
)
def test_refetch_cannot_add_evidence_to_a_different_stored_identity(box, fake, changed):
    spec = configure(box, fake)
    (job,) = fetch_board(**spec, timeout_seconds=5, client=fake.client())
    old = job.model_copy(update={"attributes": {"legacy": "keep"}, **changed})
    box.store.add_job(old)
    box.fetch_boards(wait=True)
    assert box.store.job(old.id) == old


def test_failed_or_missing_response_does_not_refresh_legacy_evidence(box, fake):
    spec = configure(box, fake)
    (job,) = fetch_board(**spec, timeout_seconds=5, client=fake.client())
    old = job.model_copy(update={"attributes": {}})
    box.store.add_job(old)
    fake.failing.add(spec["board"])
    box.fetch_boards(wait=True)
    assert box.store.job(old.id) == old
    fake.failing.clear()
    fake.greenhouse[spec["board"]] = []
    box.fetch_boards(wait=True)
    assert box.store.job(old.id) == old


@pytest.mark.parametrize("evidence", [None, "", "Other Employer", " ziprecruiter "])
def test_missing_or_wrong_evidence_keeps_board_placeholder_protected(box, fake, evidence):
    spec = configure(box, fake)
    (job,) = fetch_board(**spec, timeout_seconds=5, client=fake.client())
    attributes = {} if evidence is None else {"configured_company": evidence}
    box.store.add_job(job.model_copy(update={"attributes": attributes}))
    assert applicants.protected_company(box, job.id, SimpleNamespace(careful_companies=[]))


@pytest.mark.parametrize("company", ["Greenhouse", "Unknown", "Confidential", "N/A", ""])
def test_evidence_does_not_bypass_source_equality_or_unknown_company(box, fake, company):
    spec = configure(box, fake, company=company)
    (job,) = fetch_board(**spec, timeout_seconds=5, client=fake.client())
    box.store.add_job(job)
    assert applicants.protected_company(box, job.id, SimpleNamespace(careful_companies=[]))


@pytest.mark.parametrize(
    "field,value",
    [("source", "greenhouse"), ("board", "ziprecruiter"), ("attributes", {"configured_company": "ZipRecruiter"})],
)
def test_manual_import_cannot_assert_board_evidence(box, field, value):
    path = box.data_dir / "synthetic-jobs.json"
    path.write_text(json.dumps([{"title": "SYNTHETIC", "company": "ZipRecruiter", field: value}]))
    with pytest.raises(InvariantError, match="Extra inputs are not permitted"):
        box.import_jobs(str(path))
    assert box.store.jobs() == []
