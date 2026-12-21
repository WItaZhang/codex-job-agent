"""Import synthetic jobs and intent into a fresh calibration session."""

import json

import yaml

from tests.support import BASE_INTENT, BASE_VOCAB


def write_init(box, intent=None, compensation=None) -> str:
    path = box.data_dir / "intent.yaml"
    path.write_text(
        yaml.safe_dump(
            {
                "synthetic": True,
                "intent": intent or BASE_INTENT,
                "compensation": compensation,
                "vocabulary": BASE_VOCAB,
            },
            allow_unicode=True,
        ),
        encoding="utf-8",
    )
    return str(path)


def import_jobs(box, jobs: list[dict]) -> list[str]:
    path = box.data_dir / "jobs.json"
    path.write_text(json.dumps(jobs, ensure_ascii=False), encoding="utf-8")
    return box.import_jobs(str(path))["job_ids"]


def tagged(box, specs: list[tuple[str, list[str]]]) -> list[str]:
    ids = import_jobs(
        box, [{"id": job_id, "title": f"Job {job_id}", "description": "SYNTHETIC"} for job_id, _ in specs]
    )
    for job_id, tags in specs:
        box.submit_job_tags(job_id, tags)
    return ids


def _pool(box):
    specs = [(f"good{i}", ["role.ml_engineering", "specialty.ai_infra", f"tech_stack.t{i}"]) for i in range(8)]
    specs += [(f"mid{i}", ["role.backend_engineering", f"tech_stack.m{i}"]) for i in range(4)]
    specs += [(f"avoid{i}", ["role.ml_engineering", "company_type.big_tech", f"tech_stack.a{i}"]) for i in range(2)]
    specs += [("senior", ["role.ml_engineering", "specialty.ai_infra", "seniority.senior"])]
    return tagged(box, specs)
