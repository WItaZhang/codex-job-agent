"""SYNTHETIC journeys through the shared tools. Collectors, pages and agents are explicit fakes."""

import json
import socket
from pathlib import Path

import httpx
import pytest
import yaml

from intent_job_agent.domain import InvariantError
from tests.apply import gates
from tests.apply.fakes import DAY, SECRETS, add_jobs, write_letters

box = gates.box


def test_four_skill_tool_journey_without_external_business(box, monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("external network forbidden in synthetic journey")

    monkeypatch.setattr(socket.socket, "connect", forbidden)
    for key in ("GEMINI_API_KEY", "OPENAI_API_KEY", "LLM_URL", "INTENT_AGENT_PROXY"):
        monkeypatch.delenv(key, raising=False)
    box.settings = box.settings.model_copy(update={"apply": box.settings.apply.model_copy(update={"review_first": 0})})
    boards = [
        {
            "provider": "greenhouse",
            "board": f"synthetic{n}",
            "company": "Stripe, Inc." if n == 1 else f"Synthetic Co {n}",
        }
        for n in range(24)
    ]
    (box.data_dir / box.settings.discovery.boards_file).write_text(yaml.safe_dump({"boards": boards}))
    calls = []

    def collector(request):
        calls.append(request)
        token = request.url.path.split("/")[3]
        return httpx.Response(
            200,
            json={
                "jobs": [
                    {
                        "id": token,
                        "absolute_url": f"https://jobs.example.test/{token}",
                        "title": f"Synthetic ML role {token}",
                        "content": "Synthetic machine learning position",
                        "location": {"name": "Seattle, US"},
                    }
                ]
            },
        )

    box.http_client = httpx.Client(transport=httpx.MockTransport(collector))
    result = box.fetch_boards(wait=True)
    assert sum(board["new"] for board in result["boards"]) == 24
    assert len(calls) == 24
    assert len(box.network_history()["sites"]) == 24
    all_jobs = box.store.jobs()
    ordinary = [job for job in all_jobs if job.company != "Stripe, Inc."]
    protected = next(job for job in all_jobs if job.company == "Stripe, Inc.")
    jobs = [ordinary[0], protected, *ordinary[1:]]
    for n, job in enumerate(jobs):
        tags = ["location.us.seattle", "role.ml_engineering" if n < 18 else "role.data_science"]
        if n == 0:
            tags.append("specialty.ai_infra")
        box.submit_job_tags(job.id, tags)
    day = "2026-10-23"
    today = box.select_today(day)["jobs"]
    assert [j["slot"] for j in today].count("recommended") == 7
    assert [j["slot"] for j in today].count("exploration") == 3
    target = next(j for j in today if j["job_id"] == jobs[0].id)
    # This is an explicit synthetic user message, not a model-inferred label.
    response = box.record_labels(
        day,
        [
            {
                "job_id": target["job_id"],
                "value": "reject",
                "reason_text": "Synthetic user: no more AI infrastructure",
                "understanding": {"keys": ["specialty.ai_infra"]},
            }
        ],
    )
    analysis = box.get_analysis(response["analyses"][0]["id"])
    option = next(o for o in analysis["options"] if "proposal_id" in o)
    changed = box.decide(analysis["id"], option["n"], option["summary"])
    assert changed["version"] == 2
    listing = box.build_apply_list(day)
    assert listing["jobs"]
    assert json.loads(Path(listing["files"]["json"]).read_text())
    selected = [jobs[n].id for n in (1, 2, 3)]
    write_letters(box, selected)
    box.apply_runner = gates.GateRunner({selected[2]: ("held", "login_issue", ["Synthetic login gate"])})
    batch = box.prepare_apply_batch(day, only=selected)
    box.start_applying(batch["batch_id"], batch["summary"])
    status = box.apply_status()
    assert status["status"] == "done"
    applications = box.store.applications()
    assert applications[selected[0]]["status"] == "waiting"
    assert applications[selected[1]]["status"] == "applied"
    assert applications[selected[2]]["status"] == "held"
    assert all(spec.mode != "submit" or spec.company != "Stripe, Inc." for spec in box.apply_runner.calls)


def test_list_changes_and_fill_only_work_never_become_intent_feedback(box):
    """A list can be refreshed, marked and handed off without a label or permission to submit."""
    intent = box.get_intent()
    ordinary, protected, skipped = add_jobs(box, ["Synthetic Co", "Stripe, Inc.", "Other Co"])
    ranked = box.build_apply_list(DAY, limit=0)
    assert ranked["pending"] == 3 and ranked["jobs"] == []
    assert all(Path(ranked["files"][kind]).is_file() for kind in ("html", "json", "csv"))
    box.mark_applications([skipped], "skipped")
    assert {j["job_id"] for j in box.build_apply_list(DAY)["jobs"]} == {ordinary, protected}
    for job in (ordinary, protected):
        assert box.save_cover_letter(job, "ml")["letter"] is False

    batch = box.prepare_apply_batch(DAY, stop_before_submit=True)
    assert {j["letter"] for j in batch["jobs"]} == {"none"}
    with pytest.raises(InvariantError, match="summary"):
        box.start_applying(batch["batch_id"], batch["summary"] + " changed")
    assert not box.apply_runner.calls
    box.start_applying(batch["batch_id"], batch["summary"])
    assert box.apply_status()["status"] == "done"
    assert {spec.job_id: spec.mode for spec in box.apply_runner.calls} == {ordinary: "stop", protected: "stop"}
    assert {key: row["status"] for key, row in box.store.applications().items()} == {
        ordinary: "waiting",
        protected: "waiting",
        skipped: "skipped",
    }
    box.mark_applications([skipped], "pending")
    assert [j["job_id"] for j in box.build_apply_list(DAY)["jobs"]] == [skipped]
    assert box.get_intent() == intent and not box.store.labels() and not box.list_open_analyses()


def test_fill_just_the_third_job_keeps_its_identity_after_the_list_changes(box):
    """The user names a row in the displayed list, even if the next refresh changes its rank."""
    add_jobs(box, ["Synthetic A", "Synthetic B", "Synthetic C", "Synthetic D"])
    first, second, third, fourth = [row["job_id"] for row in box.build_apply_list(DAY)["jobs"]]
    box.mark_applications([first], "skipped")
    assert box.build_apply_list(DAY)["jobs"][2]["job_id"] == fourth
    box.save_cover_letter(third, "ml")

    batch = box.prepare_apply_batch(DAY, only=[third], stop_before_submit=True)
    assert [row["job_id"] for row in batch["jobs"]] == [third]
    box.start_applying(batch["batch_id"], batch["summary"])
    assert [(call.job_id, call.mode) for call in box.apply_runner.calls] == [(third, "stop")]
    assert box.store.applications()[third]["status"] == "waiting"
    assert [row["job_id"] for row in box.build_apply_list(DAY)["jobs"]] == [second, fourth]
    with pytest.raises(InvariantError, match="not pending"):
        box.prepare_apply_batch(DAY, only=[third], stop_before_submit=True)


def test_runner_failure_hides_contact_data_even_in_an_all_submit_step(box):
    """Without a fill-only job the step still needs to redact its failure report."""
    (job,) = add_jobs(box, ["Synthetic Co"])
    box.save_cover_letter(job, "ml")
    batch = box.prepare_apply_batch(DAY, only=[job])
    assert batch["jobs"][0]["mode"] == "submit"

    def broken_runner(spec):
        raise RuntimeError(f"synthetic worker error for {SECRETS[0]}")

    box.apply_runner = broken_runner
    box.start_applying(batch["batch_id"], batch["summary"])
    status = box.apply_status()
    assert status["status"] == "failed"
    assert "synthetic worker error" in status["error"]
    assert SECRETS[0] not in json.dumps(status)
    assert box.store.activity() is None
