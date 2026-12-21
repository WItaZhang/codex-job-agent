"""Synthetic local checkouts only. No real account, source, network or application."""

import json
from pathlib import Path

import pytest

from intent_job_agent import materials
from intent_job_agent.domain import InvariantError
from intent_job_agent.tools.apply import applicants, runner_inputs, tailor
from tests.apply import fakes
from tests.apply.fakes import DAY, RESUME, add_jobs, letter
from tests.materials.checkout import DIRECTIONS, configure, publish, switch
from tests.materials.checkout import source as source

box = fakes.box


def test_switch_is_reversible_and_limited_to_materials(box, source):
    base = box.data_dir / "applicant/applicant.yaml"
    before = base.read_bytes()
    old = box.files.load_applicant()
    assert box.get_resume("ml")["text"] == RESUME
    assert switch(box, "check")["available"] and not box.get_apply_setup(materials_only=True)["enabled"]
    assert switch(box, "on")["enabled"]
    app = box.files.load_applicant()
    assert len(app.resumes) == 6
    assert app.resume("recommendation_algorithm").pdf == source / "final/rec_algorithm.pdf"
    assert app.resume("general_mle").tex == source / "final/general_mle.tex"
    assert not app.apply_agent_read
    for field in ("profile", "careful_companies", "onsite_ok", "relocation", "open_answers", "chrome_user_data_dir"):
        assert getattr(app, field) == getattr(old, field)
    assert box.get_resume("general_mle")["text"] == RESUME + "general_mle"
    with pytest.raises(InvariantError):
        box.get_resume("ml")
    source.rename(source.with_name("missing"))
    status = box.get_apply_setup(materials_only=True)
    assert status["enabled"] and not status["available"] and status["problem"]
    with pytest.raises(InvariantError, match="Qianqian"):
        box.get_cover_letter_materials()
    assert not switch(box, "off")["enabled"]
    assert box.files.load_applicant() == old and base.read_bytes() == before


@pytest.mark.parametrize(
    "failure",
    [
        "wrong_branch",
        "wrong_tree",
        "missing",
        "unpublished",
        "link",
        "parent_link",
        "unsafe_note",
        "bad_config",
        "blank_pdf",
        "missing_role",
    ],
)
def test_fail_closed_without_changing_mode(box, source, failure, tmp_path, monkeypatch):
    pdf = source / "final/general_mle.pdf"
    if failure == "wrong_branch":
        configure(box, branch="not-primary")
    elif failure == "wrong_tree":
        configure(box, root=str(source / "final"))
    elif failure == "missing":
        pdf.unlink()
    elif failure == "unpublished":
        pdf.write_bytes(b"%PDF-1.4 changed")
    elif failure == "link":
        external = tmp_path / "same.pdf"
        pdf.rename(external)
        pdf.symlink_to(external)
    elif failure == "parent_link":
        (source / "interview").rename(tmp_path / "notes")
        (source / "interview").symlink_to(tmp_path / "notes")
    elif failure == "unsafe_note":
        configure(box, interview=["../unlisted.md"])
    elif failure == "bad_config":
        configure(box, unexpected="sensitive-sentinel")
    elif failure == "blank_pdf":
        monkeypatch.setattr(materials, "pdf_text", lambda *args: "")
    else:
        (source / ".claude/resume-eval/roles/general_mle.md").unlink()
    mode = box.data_dir / "applicant/materials.yaml"
    before = mode.read_bytes()
    with pytest.raises(InvariantError, match="Qianqian") as error:
        switch(box, "on")
    assert "sensitive-sentinel" not in str(error.value)
    assert mode.read_bytes() == before


def test_current_notes_are_opt_in_and_unconfirmed_numbers_are_not_authority(box, source):
    (source / ".claude/resume-eval/approved_numbers.txt").write_text("12 548")
    result = switch(box, "on")
    assert result["warnings"] and "548" not in str(result)
    listing = box.get_cover_letter_materials()
    assert "OBSOLETE" not in str(listing) and "old/skill" not in str(listing)
    assert [e["id"] for e in listing["evidence"]] == ["evidence/project.md"]
    assert box.get_cover_letter_file("context/1")["text"] == "Concise synthetic style"
    assert "general_mle" in box.get_cover_letter_file("resume_selection")["text"]
    assert "discovery only" in box.get_cover_letter_file("evidence/project.md")["text"]
    (source / "interview/project.md").write_text("Updated local notes")
    assert box.get_tailor_file("evidence/project.md")["text"] == "Updated local notes"
    assert box.get_tailor_file("role/general_mle")["text"] == "Role general_mle"
    assert box.get_tailor_file("resume/general_mle")["text"] == "Synthetic tex general_mle"
    assert tailor.tailor(box).load()[1].approved() == set()
    for get in (box.get_cover_letter_file, box.get_tailor_file):
        for bad in ("evidence/unlisted.md", "evidence/../unlisted.md", "evidence/.env", "evidence/profile.json"):
            with pytest.raises(InvariantError):
                get(bad)
    with pytest.raises(InvariantError):
        box.get_tailor_file("approved_numbers")


def test_pending_facts_stop_application_and_keep_materials_readable_without_profile_access(box, source, monkeypatch):
    switch(box, "on")
    read = Path.read_text

    def limited(path, *args, **kwargs):
        assert path.name not in {"profile.json", ".env", "answers.yaml", "checklist.yaml", "open_answers.yaml"}
        return read(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", limited)
    status = box.get_apply_setup(materials_only=True)
    assert len(status["pending_facts"]) == 3 and "sponsorship_opt_named" in str(status)
    assert "begin_immediately" in str(status) and "contact.location" in str(status)
    assert "Synthetic note" not in str(status)
    assert box.get_resume("sde")["material_version"]
    setup = box.get_apply_setup(check_connections=True)
    assert not setup["can_start_web"] and not setup["ready"] and len(setup["pending_facts"]) == 3
    with pytest.raises(InvariantError, match="sponsorship_future"):
        box.prepare_apply_batch(DAY)
    with pytest.raises(InvariantError, match="begin_immediately"):
        box.start_form_fill("unused.yaml")
    assert applicants.submission_block(box, "unused")


def test_published_changes_do_not_reuse_letters_or_old_files(box, source):
    job = add_jobs(box, ["Synthetic Co"])[0]
    assert box.save_cover_letter(job, "ml", letter())["ok"]
    old_files = box.files.letter_files(job)
    before = [p.read_bytes() for p in old_files]
    configure(box, pending_facts=[])
    switch(box, "on")
    assert not box.files.has_choice(job)
    version = box.get_resume("general_mle")["material_version"]
    assert box.save_cover_letter(job, "general_mle", letter(), material_version=version)["ok"]
    assert box.files.has_choice(job)
    assert runner_inputs.application_spec(box, job, "stop").resume_pdf == source / "final/general_mle.pdf"
    pdf = source / "final/general_mle.pdf"
    pdf.write_bytes(pdf.read_bytes() + b" new publication")
    pdf.with_suffix(".tex").write_text("Synthetic tex new publication")
    publish(source)
    assert "new publication" in box.get_resume("general_mle")["text"]
    assert not box.files.has_choice(job)
    with pytest.raises(InvariantError, match="version"):
        box.save_cover_letter(job, "general_mle", letter(), material_version=version)
    switch(box, "off")
    assert box.files.has_choice(job) and [p.read_bytes() for p in old_files] == before


def test_local_only_never_probes_source(box, source, monkeypatch):
    configure(box, mode="qianqian")
    box.settings = box.settings.model_copy(update={"execution_mode": "local_only"})
    monkeypatch.setattr(materials, "catalog", lambda *_: pytest.fail("external lookup"))
    with pytest.raises(InvariantError, match="local.only"):
        box.get_resume("general_mle")


def test_single_file_publication_and_later_drift_are_not_a_pair(box, source):
    switch(box, "on")
    tex = source / "final/general_mle.tex"
    tex.write_text("New synthetic source without corresponding PDF")
    state = box.get_apply_setup(materials_only=True)
    assert not state["available"] and state["enabled"]
    with pytest.raises(InvariantError, match="unpublished"):
        box.get_resume("general_mle")
    publish(source)
    with pytest.raises(InvariantError, match="pair"):
        box.get_resume("general_mle")
    with pytest.raises(InvariantError, match="pair"):
        box.get_tailor_file("resume/general_mle")


def test_unresolved_fields_are_independent_of_material_selection_and_block_before_side_effects(box, source):
    switch(box, "on")
    for mode in ("on", "off"):
        if mode == "off":
            switch(box, mode)
            assert box.get_resume("ml")["text"] == RESUME
        for action in (
            lambda: box.start_applying("unused", "unused"),
            lambda: box.resume_applying(["unused"], "unused"),
            lambda: box.prepare_resume(["unused"]),
            lambda: box.resume_form_fill("unused", "unused", "unused"),
        ):
            with pytest.raises(InvariantError, match="contact.location"):
                action()
        assert not box.get_apply_setup()["can_start_web"]


def test_status_and_setup_do_not_open_notes_or_legacy_materials(box, source, monkeypatch):
    switch(box, "on")
    for name in ("SKILL.md", "../facts.md"):
        (source.parent / "old/skill" / name).unlink()
    original = Path.open

    def guarded(path, *args, **kwargs):
        if path.parent == source / "interview":
            pytest.fail("read an interview note without an evidence request")
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", guarded)
    assert box.get_apply_setup(materials_only=True, check_connections=True)["available"]
    assert box.get_cover_letter_materials()["evidence"]
    assert box.get_resume("sde")["text"].endswith("sde")


def test_damaged_or_duplicate_mode_does_not_activate_default_materials(box, source):
    switch(box, "on")
    config = box.data_dir / "applicant/materials.yaml"
    config.write_text(config.read_text() + "\nmode: default\n")
    with pytest.raises(InvariantError, match="materials.yaml"):
        box.get_resume("ml")


def test_tailoring_routes_and_archives_are_isolated_and_adoptions_stay_bound(box, source, monkeypatch):
    from intent_job_agent.resume_tailor.service import Tailor
    from tests.materials.tailoring import FakePrograms

    box.tailor_programs = FakePrograms()
    monkeypatch.setattr(Tailor, "_evaluator_status", lambda self: {"host": None})
    (job,) = add_jobs(box, ["Test Co"])
    default_root = tailor.tailor(box).root
    switch(box, "on")
    setup = box.get_tailor_setup()
    assert set(setup["directions"]) == set(DIRECTIONS)
    assert setup["material_source"]["routes"]["recommendation_algorithm"] == "rec_algorithm"
    selected = box.get_resume("general_mle")
    run_id = box.start_tailor_run("general_mle", "general_mle", "Synthetic choice", job_id=job, mode="base")["run_id"]
    archive = tailor.tailor(box).run_dir(run_id)
    assert archive != default_root / run_id
    meta = json.loads((archive / "meta.json").read_text())
    assert meta["material_version"] == selected["material_version"]
    box.adopt_tailored_resume(job, run_id, "v00")
    adopted = box.files.load_applicant().tailored_for(job)
    assert adopted is not None
    assert "Synthetic tex" in box.get_resume(adopted.id)["text"]
    with pytest.raises(InvariantError, match="tailored"):
        box.files.load_applicant().resume_for("different", adopted.id)
    switch(box, "off")
    assert box.files.load_applicant().tailored_for(job).sha256 == adopted.sha256
    with pytest.raises(InvariantError, match="No tailoring"):
        box.get_tailor_run(run_id)
    switch(box, "on")
    adopted.pdf.write_bytes(b"changed approved PDF")
    with pytest.raises(InvariantError, match="changed"):
        box.get_resume(adopted.id)


def test_general_mle_reads_only_direction_index_and_requested_pair(box, source, monkeypatch):
    switch(box, "on")
    opened = []
    original = Path.open

    def observe(path, *args, **kwargs):
        if path.is_relative_to(source):
            opened.append(path.relative_to(source).as_posix())
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", observe)
    assert box.get_resume("general_mle")["text"].endswith("general_mle")
    assert set(opened) == {".claude/resume-eval/directions.json", "final/general_mle.pdf", "final/general_mle.tex"}
