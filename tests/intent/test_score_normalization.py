"""Score normalization: each dimension's points are capped and
weighted by the share the user configured. SYNTHETIC intents and jobs; `eN` / `dN` name example N and default N."""

from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError

from intent_job_agent.config import Settings
from intent_job_agent.domain import DIMENSIONS, Compensation, IntentModel, Salary
from intent_job_agent.intent.scoring import is_recommended, score_job

ROOT = Path(__file__).resolve().parents[2]
DEFAULT = ROOT / "configs/default.yaml"
WEIGHTS = {"role": 30, "specialty": 30, "seniority": 20, "location": 10, "domain": 5, "tech_stack": 5}


def configured(**scoring) -> Settings:
    """The shipped settings with fixed scoring values, so these tests do not move when the file is tuned."""
    raw = yaml.safe_load(DEFAULT.read_text(encoding="utf-8"))
    raw["scoring"].update(
        {
            "dimension_cap": 2,
            "dimension_weights": dict(WEIGHTS),
            "recommend_threshold": 0.30,
            "salary_below_floor_penalty": 0.25,
            **scoring,
        }
    )
    return Settings.model_validate(raw)


S = configured()
INTENT = {
    "role": {
        "ml_engineering": {"level": "strong_prefer"},
        "hardware_engineering": {"level": "strong_avoid"},
        "data_science": {
            "level": "strong_avoid",
            "exceptions": [{"when": "specialty.risk_control", "level": "prefer"}],
        },
    },
    "specialty": {
        "risk_control": {"level": "strong_prefer"},
        "llm_agents": {"level": "prefer"},
        "robotics": {"level": "strong_avoid"},
    },
    "seniority": {"new_grad": {"level": "strong_prefer"}, "mid": {"level": "exclude"}},
    "location": {"us.bay_area": {"level": "strong_prefer"}, "us.chicago": {"level": "avoid"}},
    "tech_stack": {"python": {"level": "prefer"}, "pytorch": {"level": "prefer"}, "sql": {"level": "prefer"}},
    "work_mode": {"remote": {"level": "prefer"}},
    "sponsorship": {"no_sponsorship": {"level": "exclude"}},
    "degree_requirement": {"phd": {"level": "exclude"}},
}


def result(tags, settings=S, intent=INTENT, salary=None, compensation=None):
    return score_job(IntentModel.build(intent, compensation=compensation), tags, salary, settings)


def scored(tags, **kw):
    return result(tags, **kw).score


def recommended(tags, **kw):
    settings = kw.get("settings", S)
    return is_recommended(result(tags, **kw), settings)


def test_e1_one_strongly_preferred_role_reaches_the_line():
    assert scored(["role.ml_engineering"]) == pytest.approx(0.30)
    assert recommended(["role.ml_engineering"])  # equal to the line counts as recommended


def test_e2_a_preferred_place_alone_does_not_recommend_a_job():
    assert scored(["location.us.bay_area"]) == pytest.approx(0.10)
    assert not recommended(["location.us.bay_area"])


def test_e3_d1_a_dimension_is_capped_however_many_keys_match():
    two = scored(["tech_stack.python", "tech_stack.pytorch"])
    three = scored(["tech_stack.python", "tech_stack.pytorch", "tech_stack.sql"])
    assert two == three == pytest.approx(0.05)
    assert scored(["tech_stack.python"]) == pytest.approx(0.025)  # below the cap, points still add up
    assert not recommended(["tech_stack.python", "tech_stack.pytorch", "tech_stack.sql"])


def test_e4_a_strongly_avoided_role_is_not_bought_back_by_place_and_stack():
    tags = ["role.hardware_engineering", "location.us.bay_area", "tech_stack.python"]
    assert scored(tags) == pytest.approx(-0.175)
    assert not recommended(tags)


def test_e5_an_exception_replaces_the_level_inside_its_dimension():
    with_keyword = ["role.data_science", "specialty.risk_control"]
    assert scored(with_keyword) == pytest.approx(0.45)
    assert recommended(with_keyword)
    without = ["role.data_science", "location.us.bay_area"]
    assert scored(without) == pytest.approx(-0.20)
    assert not recommended(without)


def test_e6_d1_avoid_and_prefer_in_one_dimension_offset_each_other():
    assert scored(["specialty.robotics", "specialty.llm_agents"]) == pytest.approx(-0.15)
    tags = ["role.ml_engineering", "specialty.robotics", "specialty.llm_agents", "location.us.bay_area"]
    assert scored(tags) == pytest.approx(0.25)
    assert not recommended(tags)


def test_e7_seniority_is_scored_and_its_exclusions_hold():
    assert scored(["role.ml_engineering", "seniority.new_grad"]) == pytest.approx(0.50)
    excluded = result(["role.ml_engineering", "specialty.risk_control", "seniority.mid"])
    assert excluded.excluded and excluded.excluded_by == ("seniority.mid",)
    assert not is_recommended(excluded, S)


def test_e8_a_dimension_without_a_weight_scores_nothing():
    assert scored(["role.ml_engineering", "work_mode.remote"]) == scored(["role.ml_engineering"])
    assert scored(["work_mode.remote"]) == 0


def test_e8_hard_constraints_hold_in_a_dimension_without_a_weight():
    assert result(["role.ml_engineering", "sponsorship.no_sponsorship"]).excluded
    assert result(["role.ml_engineering", "degree_requirement.phd"]).excluded
    must_be_remote = {**INTENT, "work_mode": {"remote": {"level": "require"}}}
    assert result(["role.ml_engineering", "work_mode.onsite"], intent=must_be_remote).excluded
    assert result(["role.ml_engineering"], intent=must_be_remote).excluded
    kept = result(["role.ml_engineering", "work_mode.remote"], intent=must_be_remote)
    assert not kept.excluded and kept.score == pytest.approx(0.30)


def test_e9_several_places_still_count_once_by_the_best():
    assert scored(["location.us.bay_area", "location.us.chicago"]) == pytest.approx(0.10)
    assert scored(["location.us.chicago"]) == pytest.approx(-0.05)


def test_e10_a_salary_below_the_floor_costs_the_configured_penalty():
    floor = Compensation(currency="USD", period="year", floor=150000)
    low = Salary(currency="USD", period="year", min=90000, max=100000)
    high = Salary(currency="USD", period="year", min=150000, max=180000)
    tags = ["role.ml_engineering", "seniority.new_grad"]
    below = result(tags, salary=low, compensation=floor)
    assert below.score == pytest.approx(0.50 - 0.25) and below.below_salary_floor and not below.excluded
    assert scored(tags, salary=high, compensation=floor) == pytest.approx(0.50)
    assert scored(tags, salary=None, compensation=floor) == pytest.approx(0.50)


def test_e11_weights_are_relative_to_their_sum():
    fractions = configured(dimension_weights={name: weight / 100 for name, weight in WEIGHTS.items()})
    for tags in (
        ["role.ml_engineering", "seniority.new_grad"],
        ["role.hardware_engineering", "location.us.bay_area", "tech_stack.python"],
        ["role.data_science", "specialty.risk_control"],
    ):
        assert scored(tags, settings=fractions) == scored(tags)
        assert recommended(tags, settings=fractions) == recommended(tags)


def test_the_score_stays_between_minus_one_and_one():
    best = ["role.ml_engineering", "specialty.risk_control", "specialty.llm_agents", "seniority.new_grad"]
    best += ["location.us.bay_area", "tech_stack.python", "tech_stack.pytorch", "tech_stack.sql"]
    assert scored(best) == pytest.approx(0.30 + 0.30 + 0.20 + 0.10 + 0.05)  # no soft domain entry: 0.95, not 1
    assert -1 <= scored(["role.hardware_engineering", "specialty.robotics", "location.us.chicago"]) <= 1


def test_contributions_still_list_each_entry_with_its_level_points():
    listed = result(["role.ml_engineering", "tech_stack.python", "work_mode.remote"]).contributions
    assert sorted((ref, level.value, value) for ref, level, value in listed) == [
        ("role.ml_engineering", "strong_prefer", 2),
        ("tech_stack.python", "prefer", 1),
        ("work_mode.remote", "prefer", 1),
    ]


@pytest.mark.parametrize(
    "scoring",
    [
        {"dimension_weights": {"role": 30, "team": 10}},  # not a dimension
        {"dimension_weights": {"role": 30, "specialty": -1}},
        {"dimension_weights": {"role": 0, "specialty": 0}},
        {"dimension_weights": {}},
        {"dimension_cap": 0},
        {"dimension_cap": -2},
    ],
)
def test_e12_a_bad_scoring_config_is_refused_when_loaded(scoring):
    with pytest.raises(ValidationError):
        configured(**scoring)


def test_e12_a_config_file_with_bad_weights_does_not_load(tmp_path):
    raw = yaml.safe_load(DEFAULT.read_text(encoding="utf-8"))
    raw["scoring"]["dimension_weights"] = {"role": 30, "team": 10}
    path = tmp_path / "settings.yaml"
    path.write_text(yaml.safe_dump(raw, allow_unicode=True), encoding="utf-8")
    with pytest.raises(Exception, match="team"):
        Settings.load(path)


SHIPPED_WEIGHTS = {"role": 30, "specialty": 35, "seniority": 20, "location": 5, "domain": 5, "tech_stack": 5}


def test_the_shipped_config_carries_the_chosen_weights_and_line():
    """Key decisions: the values chosen on 2026-12-09 (specialty 35, location 5, line 0.225), penalty 0.25."""
    scoring = Settings.load(DEFAULT).scoring
    assert scoring.dimension_weights == SHIPPED_WEIGHTS
    assert scoring.dimension_cap == 2
    assert scoring.recommend_threshold == 0.225
    assert scoring.salary_below_floor_penalty == 0.25
    assert scoring.level_points == {"strong_avoid": -2, "avoid": -1, "prefer": 1, "strong_prefer": 2}


def test_d7_the_synthetic_scenarios_use_neutral_weights():
    """Under the shared test settings every dimension weighs the same and one level point reaches the line."""
    from tests.support import points, settings

    neutral = settings()
    weights = neutral.scoring.dimension_weights
    assert len(set(weights.values())) == 1 and set(weights) == set(DIMENSIONS)
    one_point = result(["work_mode.remote"], settings=neutral)
    assert one_point.score == points(1) == neutral.scoring.recommend_threshold
    assert is_recommended(one_point, neutral)
