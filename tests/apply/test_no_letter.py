"""No cover letter by default: a job may carry only the resume it is applied with;
nothing is uploaded as a letter, and a form that requires one stops that job. Synthetic jobs and runners only."""

import pytest

from intent_job_agent import apply_bridge
from intent_job_agent.applications import apply_coordination
from intent_job_agent.domain import InvariantError
from intent_job_agent.tools.apply import runner_inputs
from tests.apply import fakes
from tests.apply.fakes import DAY, FakeRunner, add_jobs, letter, write_applicant
from tests.apply.scope import scoped
from tests.materials import checkout

box = fakes.box
source = checkout.source


def test_a_resume_only_record_lets_the_job_run_without_a_letter(box):
    write_applicant(box.data_dir)
    jobs = add_jobs(box, ["Co0", "Co1", "Stripe"])  # Stripe: careful, filled by the form-fill module
    for job in (jobs[0], jobs[2]):
        saved = box.save_cover_letter(job, "infra")
        assert saved["ok"] and saved["letter"] is False and saved["resume_id"] == "infra"
    assert box.save_cover_letter(jobs[1], "ml", letter())["ok"]
    batch = box.prepare_apply_batch(DAY)
    assert {j["job_id"]: j["letter"] for j in batch["jobs"]} == {jobs[0]: "none", jobs[1]: "ready", jobs[2]: "none"}
    assert batch["missing_letters"] == []
    while (step := box.apply_status()["next"] or (batch if not box.apply_runner.calls else None)) is not None:
        box.start_applying(batch["batch_id"], step["summary"])
    specs = {spec.job_id: spec for spec in box.apply_runner.calls}
    assert set(specs) == set(jobs)
    for job in (jobs[0], jobs[2]):
        assert specs[job].no_letter and not specs[job].letter_txt.exists() and specs[job].resume_pdf.stem == "infra"
    assert not specs[jobs[1]].no_letter and specs[jobs[1]].letter_txt.is_file()
    fills = {spec.job_id for spec, _ in box.form_fill_runner.fills}
    assert jobs[2] in fills


def test_the_prompt_never_lets_the_agent_write_a_letter(box):
    write_applicant(box.data_dir)
    (job,) = add_jobs(box, ["Co0"])
    box.save_cover_letter(job, "ml")
    spec = runner_inputs.application_spec(box, job, "submit")
    prompt = apply_bridge.build_prompt(spec, box.data_dir, box.settings, box.files.load_applicant().profile)
    assert "RESULT:FAILED:cover_letter_required" in prompt
    assert "write 2 factual" not in prompt and "Never write one" in prompt
    assert box.save_cover_letter(job, "ml", letter())["ok"]  # writing one later is an explicit choice to send it
    with_letter = apply_bridge.build_prompt(
        runner_inputs.application_spec(box, job, "submit"),
        box.data_dir,
        box.settings,
        box.files.load_applicant().profile,
    )
    assert "cover_letter_required" not in with_letter
    box.save_cover_letter(job, "infra")  # and choosing no letter again wins over the old one
    assert runner_inputs.application_spec(box, job, "submit").no_letter


def test_a_required_letter_stops_the_job_and_is_flagged(box):
    write_applicant(box.data_dir)
    jobs = add_jobs(box, ["Co0", "Co1"])
    for job in jobs:
        box.save_cover_letter(job, "ml")
    note = ["NOTE: Cover letter (required)"]
    box.apply_runner = FakeRunner({jobs[0]: ("failed", "cover_letter_required", note)})
    batch = box.prepare_apply_batch(DAY)
    box.start_applying(batch["batch_id"], batch["summary"])
    status = box.apply_status()
    by_id = {item["job_id"]: item for item in status["jobs"]}
    assert by_id[jobs[0]]["result"] == "failed" and by_id[jobs[0]]["reason"] == "cover_letter_required"
    view = apply_coordination.progress(status)
    (item,) = [b for b in view["blockers"] if b["job_id"] == jobs[0]]
    assert item["code"] == "cover_letter_required" and not item["retry"]


def test_resume_choice_is_validated(box):
    write_applicant(box.data_dir)
    (job,) = add_jobs(box, ["Co0"])
    with pytest.raises(InvariantError):
        box.save_cover_letter(job, "missing")
    with pytest.raises(InvariantError):
        box.save_cover_letter(job, "ml", material_version="unexpected")


def test_material_mode_binds_the_resume_choice_to_its_version(box, source):
    sid = scoped(box)["selection_id"]
    version = box.get_resume("general_mle")["material_version"]
    with pytest.raises(InvariantError, match="version"):
        box.save_cover_letter("j00", "general_mle")
    assert box.save_cover_letter("j00", "general_mle", material_version=version)["letter"] is False
    assert box.files.has_choice("j00") and runner_inputs.application_spec(box, "j00", "stop").no_letter
    batch = box.prepare_apply_batch(selection_id=sid)
    assert "j00" not in batch["missing_letters"]
    pdf = source / "final/general_mle.pdf"
    pdf.write_bytes(pdf.read_bytes() + b" new publication")
    pdf.with_suffix(".tex").write_text("Synthetic tex new publication")
    checkout.publish(source)
    assert not box.files.has_choice("j00")  # a new publication needs the choice again
