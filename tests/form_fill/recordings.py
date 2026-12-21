"""Create synthetic recordings and check their contents for leaked test values."""

from intent_job_agent.form_fill.models import ReadField
from intent_job_agent.form_fill.recorder import Recorder, Snapshot
from intent_job_agent.form_fill.recording import Capture, RecordingStore

PROFILE = {
    "personal": {
        "full_name": "Sam Example",
        "email": "sam.synthetic@example.test",
        "phone": "555-010-0199",
        "city": "Riverton",
        "address": "12 Elm Street",
        "postal_code": "40001",
        "linkedin_url": "https://www.linkedin.com/in/sam-synthetic",
        "password": "synthetic-password-1",
    }
}

SECRETS = (
    "sam.synthetic@example.test",
    "sam.synthetic%40example.test",
    "555-010-0199",
    "5550100199",
    "12 Elm Street",
    "synthetic-password-1",
)

URL = "https://jobs.example.test/acme/apply"


def field(question, value="", control="text", section=""):
    return ReadField(id="p1.0", question=question, origin="control", control=control, value=value, section=section)


def snap(*fields, marker=("Apply",), url=URL, at="2026-10-20T10:00:00"):
    return Snapshot(tab="T1", url=url, marker=tuple(marker), fields=tuple(fields), read_at=at)


def capture(html="<html><body>form</body></html>"):
    return Capture(html=html, screenshot=b"\x89PNG synthetic", why="", mhtml=None)


def leaks(root) -> list[str]:
    found = []
    for path in root.rglob("*"):
        if path.is_file():
            text = path.read_bytes().decode("utf-8", errors="replace")
            found += [f"{path.name}: {secret}" for secret in SECRETS if secret in text]
    return found


def three_pages(tmp_path, redactor, skip_filled_2=False, skip_auto_2=False):
    """A three-page form: p1 blank+filled, p2 blank + (filled or only the background read), p3 blank+final."""
    rec, store = Recorder(), RecordingStore(tmp_path, "r", "run-1", redactor)
    p1 = (field("First Name", "Sam"), field("Email", "sam.synthetic@example.test"))
    store.save(
        rec.observe(snap(field("First Name"), field("Email", "sam.synthetic@example.test"), marker=("Info",)), "blank"),
        "blank",
        capture(),
    )
    store.save(rec.observe(snap(*p1, marker=("Info",), at="2026-10-20T10:01:00"), "filled"), "filled", capture())
    store.save(rec.observe(snap(field("School"), field("Degree"), marker=("Experience",)), "blank"), "blank", capture())
    p2 = snap(
        field("School", "Example State University"),
        field("Degree", "Master of Science"),
        marker=("Experience",),
        at="2026-10-20T10:02:00",
    )
    if not skip_auto_2:
        store.save(rec.observe(p2, "auto"), "auto", None)
    if not skip_filled_2:
        store.save(rec.observe(p2, "filled"), "filled", capture())
    store.save(rec.observe(snap(field("Gender"), field("Race"), marker=("Voluntary",)), "blank"), "blank", capture())
    store.save(
        rec.observe(
            snap(field("Gender", "Female"), field("Race"), marker=("Voluntary",), at="2026-10-20T10:03:00"), "final"
        ),
        "final",
        capture(),
    )
    store.save_state(rec)
    return store
