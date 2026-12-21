"""SYNTHETIC examples and isolated toolbox defaults for offline tests."""

import json
import re
from pathlib import Path

import yaml

from intent_job_agent.config import Settings
from intent_job_agent.domain import DIMENSIONS, IntentModel, Job, Label, Vocabulary
from intent_job_agent.intent.engine import Engine, LabelInput
from intent_job_agent.intent.llm import FakeClient
from intent_job_agent.store import Store
from intent_job_agent.tools import Toolbox

ROOT = Path(__file__).resolve().parents[1]

FIXTURES = yaml.safe_load((ROOT / "tests/fixtures/scenarios.yaml").read_text(encoding="utf-8"))

assert FIXTURES["synthetic"] is True

BASE_INTENT = FIXTURES["base_intent"]

# Keys the synthetic user's vocabulary already knows. Keys outside this list are "new keys".
BASE_VOCAB = {
    "role": {"ml_engineering": [], "backend_engineering": ["后端", "server_side"], "data_science": []},
    "domain": {"fintech": ["金融科技", "支付"], "healthcare": [], "ecommerce": []},
    "specialty": {"ai_infra": [], "recsys": ["推荐算法"], "cv": [], "risk_control": ["风控"]},
    "seniority": {"senior": [], "mid": [], "new_grad": []},
    "company_type": {"big_tech": ["大厂"], "startup_growth": [], "startup_early": []},
    "location": {
        "china": [],
        "china.shanghai": [],
        "china.beijing": [],
        "china.shenzhen": [],
        "china.hangzhou": [],
        "us": [],
        "us.seattle": [],
    },
    "work_mode": {"remote": [], "hybrid": [], "onsite": []},
    "employment_type": {"full_time": [], "contract": ["外包"]},
    "tech_stack": {"python": [], "go": [], "pytorch": [], "cuda": []},
}

# The synthetic scenarios test analysis and replay, not one user's weights: every dimension weighs the same,
# so one level point is worth POINT and the recommendation line sits at one point.
POINT = 1 / (2 * len(DIMENSIONS))

NEUTRAL_SCORING = {
    "dimension_cap": 2,
    "dimension_weights": dict.fromkeys(DIMENSIONS, 1),
    "recommend_threshold": round(POINT, 6),
    "salary_below_floor_penalty": 2 * POINT,
}


def points(n: float) -> float:
    """The score of `n` level points under the neutral test weights."""
    return round(n * POINT, 6)


def settings() -> Settings:
    """Legacy explicit-review scenarios (five fill-only jobs), with notifications disabled. A notification test passes
    its own notifier."""
    loaded = Settings.load(ROOT / "configs/default.yaml")
    return loaded.model_copy(
        update={
            "apply": loaded.apply.model_copy(update={"notify": False, "review_first": 5}),
            "scoring": loaded.scoring.model_copy(update=NEUTRAL_SCORING),
        }
    )


def make_box(tmp_path, compensation=None, *, config: Settings | None = None) -> Toolbox:
    """Use a temporary database with a synthetic US search and an optional salary floor."""
    data = tmp_path / "data"
    data.mkdir()
    s = config or settings()
    box = Toolbox(s, Store(tmp_path / "agent.sqlite", s), data_dir=data)
    spec = {**BASE_INTENT, "location": {"us": {"level": "require"}}}
    doc = {"intent": spec, "vocabulary": BASE_VOCAB, "compensation": compensation}
    (data / "intent.yaml").write_text(yaml.safe_dump(doc, allow_unicode=True), encoding="utf-8")
    box.initialize_intent(str(data / "intent.yaml"))
    return box


class World:
    """A fresh store + engine for one test."""

    def __init__(self, tmp_path: Path, intent: dict | None = None, compensation=None, evidence=None, llm=None):
        self.settings = settings()
        self.store = Store(tmp_path / "agent.sqlite", self.settings)
        self.llm = llm or FakeClient()
        self.engine = Engine(self.store, self.settings, self.llm)
        self._intent = intent if intent is not None else BASE_INTENT
        self._compensation = compensation
        self._evidence = evidence or {}
        self._n = 0
        self._initialized = False

    def _id(self, prefix: str) -> str:
        self._n += 1
        return f"{prefix}-{self._n}"

    def job(self, tags, **kw) -> Job:
        return Job(id=kw.pop("id", self._id("job")), title=kw.pop("title", "Synthetic job"), tags=tags, **kw)

    def history(self, tags, value, slot="recommended", day="2026-09-20", label_id=None, **job_kw) -> Label:
        """Seed a past label without running analysis (as if it happened before this test)."""
        job = self.job(tags, **job_kw)
        self.store.add_job(job)
        label = Label(id=label_id or self._id("label"), job_id=job.id, day=day, slot=slot, value=value)
        self.store.add_label(label)
        return label

    def init(self) -> IntentModel:
        intent = IntentModel.build(self._intent, compensation=self._compensation, evidence=self._evidence)
        self.store.initialize(intent, Vocabulary.build(BASE_VOCAB))
        self._initialized = True
        return intent

    def day(self, day: str, *inputs: LabelInput):
        if not self._initialized:
            self.init()
        return self.engine.process_day(day, list(inputs))

    @property
    def intent(self) -> IntentModel:
        return self.store.current_intent()


def add_jobs(box, jobs: list[dict]) -> list[str]:
    path = box.data_dir / "jobs.json"
    path.write_text(json.dumps([{"description": "SYNTHETIC", **j} for j in jobs]), encoding="utf-8")
    return box.import_jobs(str(path))["job_ids"]


def frontmatter(path):
    text = path.read_text(encoding="utf-8")
    match = re.match(r"^---\n(.*?)\n---\n", text, re.S)
    assert match, f"{path} needs YAML frontmatter"
    return yaml.safe_load(match.group(1)), text
