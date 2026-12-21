"""Synthetic open-answer examples and a local answer bank."""

import yaml

from tests.support import ROOT

SAMPLES = yaml.safe_load((ROOT / "tests/fixtures/open_answers/samples.yaml").read_text(encoding="utf-8"))

assert SAMPLES["synthetic"] is True

CASES = {case["id"]: case for case in SAMPLES["cases"]}

HEADER = "== OPEN ANSWER EXAMPLES =="


def write_bank(path, bank) -> object:
    path.write_text("# SYNTHETIC test data\n" + yaml.safe_dump(bank, allow_unicode=True, sort_keys=False), "utf-8")
    return path
