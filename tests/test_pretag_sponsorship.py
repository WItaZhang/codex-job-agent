"""Pre-tags read explicit visa and status limits from the posting text (specs/pretag-sponsorship.md).
Every posting text here is synthetic."""

import pytest
import yaml

from intent_job_agent.domain import Job, Vocabulary
from intent_job_agent.pretag import pretag
from intent_job_agent.store import Store
from intent_job_agent.tools import Toolbox

from .conftest import BASE_INTENT, BASE_VOCAB, settings
from .test_slice2f import add_jobs

VOCAB = Vocabulary.build({**BASE_VOCAB, "sponsorship": {"sponsors": [], "no_sponsorship": []}})
NO_SPONSORSHIP = "sponsorship.no_sponsorship"


def read(description: str):
    return pretag(Job(id="j", title="Engineer", tags=[], description=description), VOCAB)


@pytest.mark.parametrize(
    "description",
    [
        # The employer refuses sponsorship (spec 1, first row).
        "About the role\nWe will not sponsor visas for this position.\nBenefits: health insurance.",
        "Please note that visa sponsorship is not available for this role.",
        "At this time, we are unable to sponsor or take over sponsorship of an employment visa.",
        "This position is not eligible for visa sponsorship.",
        "No immigration or work visa sponsorship provided for this position.",
        "* Must be legally authorized to work in the U.S. without the need for employer sponsorship, now or in the "
        "future.",
        "Legal authorization to work in the U.S. indefinitely is required.",
        "Candidates requiring sponsorship, now or in the future, will not be considered for this role.",
        "We are unable to sponsor new H-1B petitions for this position.",
        # Only citizens or an equivalent status (spec 1, second row).
        "Requirements:\n- Must be a U.S. citizen due to clients under U.S. government contracts.",
        "U.S. citizenship is required.",
        "This role requires U.S. citizenship.",
        "ITAR: to conform to export regulations, applicant must be a (i) U.S. citizen or national, (ii) U.S. lawful "
        "permanent resident, (iii) refugee, or (iv) asylee.",
        "This position is restricted to U.S. citizens or lawful permanent residents.",
        "Green card holders only.",
        # A US security clearance is required (spec 1, third row).
        "Secret clearance is required.",
        "This position requires an active TS/SCI with polygraph.",
        "Must possess an active Secret security clearance.",
        "Must be able to obtain and maintain a DoD Secret clearance.",
        "Clearance: TS/SCI",
    ],
)
def test_explicit_limits_hold_no_sponsorship_with_confidence(description):
    result = read(description)
    assert NO_SPONSORSHIP in result.tags
    assert "sponsorship" in result.confident


@pytest.mark.parametrize(
    "description",
    [
        "",
        # The employer offers or accepts sponsorship somewhere in the text (spec 3).
        "We sponsor visas.",
        "Visa sponsorship is available for this position.",
        "We do sponsor visas! However, we aren't able to successfully sponsor visas for every role.",
        "H-1B transfers welcomed. Must be authorized to work in the US without the need for new sponsorship.",
        # Questions, hedges and conditions (spec 2.2, 2.3).
        "Will you now or in the future require visa sponsorship?",
        "No sponsorship required.",
        "Sponsorship for this role is not guaranteed.",
        "We may not be able to sponsor candidates for this role.",
        "Remote roles are not eligible for U.S. visa sponsorship.",
        "U.S. citizenship may be required for certain positions.",
        "U.S. citizenship is required for most positions.",
        "US Citizenship Required for this position: No",
        "Secret clearance preferred.",
        "An active TS/SCI clearance is a plus.",
        "Ability to obtain a Secret clearance.",
        "Ability to obtain and maintain a security clearance, as required.",
        "Applicants are subject to an investigation if the duties of the position require a DOE security clearance.",
        # Equal-opportunity text and agency names are no requirement (spec 2.1).
        "All qualified applicants will receive consideration without regard to race, national origin, citizenship "
        "status, or veteran status.",
        "This employer is required to verify identity through U.S. Citizenship and Immigration Services (E-Verify).",
        # Other senses of sponsor, other statuses and other countries (spec 2.4 to 2.6).
        "We do not sponsor new security clearances.",
        "Some items are controlled without sponsorship for an export license.",
        "We offer a company-sponsored 401k.",
        "Must be a U.S. citizen or otherwise authorized to work in the U.S.",
        "Q-level clearance requires U.S. citizenship.",
        "You must be a U.S. citizen to be considered for a security clearance.",
        "Only U.S. persons are eligible to access such information without an export license.",
        "ITAR: applicant must be a (i) U.S. citizen or national, (ii) U.S. lawful permanent resident, (iii) refugee "
        "under 8 U.S.C.\n* 1157, or (iv) asylee under 8 U.S.C.\n* 1158, or be eligible to obtain the required "
        "authorizations from the U.S. Department of State.",
        "We do not currently offer employer-sponsored health insurance.",
        "Must have the ability to hold UK security clearance.",
        "Must be authorized to work in the United States.",
    ],
)
def test_unclear_or_contradicted_text_leaves_sponsorship_to_the_tagger(description):
    result = read(description)
    assert not any(tag.startswith("sponsorship.") for tag in result.tags)
    assert "sponsorship" not in result.confident


def test_sponsorship_reading_leaves_the_other_dimensions_alone():
    job = Job(
        id="j",
        title="Senior Engineer",
        location="Austin, TX",
        tags=[],
        description="Visa sponsorship is not available.",
    )
    result = pretag(job, VOCAB)
    assert set(result.tags) == {"location.us.austin", "seniority.senior", NO_SPONSORSHIP}
    assert result.confident == {"location", "seniority", "sponsorship"}


@pytest.fixture
def box(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    s = settings()
    box = Toolbox(s, Store(tmp_path / "agent.sqlite", s), data_dir=data)
    spec = {**BASE_INTENT, "sponsorship": {"no_sponsorship": {"level": "exclude"}}}
    vocab = {**BASE_VOCAB, "sponsorship": {"sponsors": [], "no_sponsorship": []}}
    (data / "intent.yaml").write_text(
        yaml.safe_dump({"intent": spec, "vocabulary": vocab}, allow_unicode=True), encoding="utf-8"
    )
    box.initialize_intent(str(data / "intent.yaml"))
    return box


def test_refused_sponsorship_is_held_back_before_tagging(box):
    add_jobs(
        box,
        [
            {"id": "refuses", "title": "ML Engineer", "description": "We will not sponsor visas for this role."},
            {"id": "citizens", "title": "ML Engineer", "description": "Must be a U.S. citizen."},
            {"id": "sponsors", "title": "ML Engineer", "description": "Visa sponsorship is available."},
            {"id": "silent", "title": "ML Engineer", "description": "Build ranking models."},
        ],
    )
    listed = box.list_untagged_jobs(limit=10)
    assert {j["job_id"] for j in listed["jobs"]} == {"sponsors", "silent"}
    assert listed["prefiltered"] == 2
