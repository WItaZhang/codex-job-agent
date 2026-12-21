"""mark_applications inside its write transaction must not open a second one (2026-12-17 batch report: with a saved
letter in Qianqian mode it failed with "database is locked"). Synthetic jobs and materials only."""

from tests.apply import fakes
from tests.apply.fakes import letter
from tests.materials import checkout
from tests.materials.checkout import configure, switch
from tests.shortlist import postings

box = fakes.box
source = checkout.source


def test_marking_a_job_with_a_saved_letter_does_not_lock_itself(box, source):
    postings.add(box, "acme-sf", "acme-sea")  # one posting, two listings: choosing one reads the letters
    configure(box, pending_facts=[])
    switch(box, "on")
    version = box.get_resume("general_mle")["material_version"]
    assert box.save_cover_letter("acme-sf", "general_mle", letter(), material_version=version)["ok"]
    box.build_apply_list(day=postings.DAY1)
    box.store.record_application_result("acme-sf", "failed", "synthetic")
    result = box.mark_applications(["acme-sf"], "pending", actor="delegated_coordinator")
    assert result["status"] == "pending" and box.store.applications()["acme-sf"]["status"] == "pending"
