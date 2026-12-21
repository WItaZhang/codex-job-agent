"""Settings loaded from configs/*.yaml. No parameter has a default in code."""

from pathlib import Path
from typing import Literal

import yaml
from pydantic import AliasChoices, BaseModel, ConfigDict, Field, field_validator

from .domain import DIMENSIONS


class _Section(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Scoring(_Section):
    """A dimension's entry points are summed, capped at ±dimension_cap and scaled to -1..1; the score is the
    weighted mean of the dimensions. A dimension without a weight counts 0 (its hard constraints still apply)."""

    level_points: dict[Literal["strong_avoid", "avoid", "prefer", "strong_prefer"], float]
    dimension_cap: float = Field(gt=0)
    dimension_weights: dict[str, float]
    recommend_threshold: float
    salary_below_floor_penalty: float
    salary_compare: Literal["max", "min"]

    @field_validator("dimension_weights")
    @classmethod
    def valid_weights(cls, weights: dict[str, float]) -> dict[str, float]:
        unknown = sorted(set(weights) - set(DIMENSIONS))
        if unknown:
            raise ValueError(f"Unknown dimensions in dimension_weights: {', '.join(unknown)}")
        if any(weight < 0 for weight in weights.values()):
            raise ValueError("dimension_weights must not be negative")
        if not sum(weights.values()) > 0:
            raise ValueError("dimension_weights needs at least one dimension with a positive weight")
        return weights


class Daily(_Section):
    recommended: int
    exploration: int
    exploration_max_from_avoid: int


class Analysis(_Section):
    max_causes: int
    max_flipped_shown: int


class AvatureDiscovery(_Section):
    request_delay_seconds: float
    max_pages: int


class SmartRecruitersDiscovery(_Section):
    """Detail reads of SmartRecruiters postings, whose list carries no text."""

    request_delay_seconds: float = Field(default=0.5, ge=0)


class RegistryScan(_Section):
    """Ranking a community board registry by matching postings, to pick boards from."""

    state_file: str = "registry_scan.sqlite"  # under storage.data_dir
    output_file: str = "boards.candidates.registry.yaml"  # under storage.data_dir
    skip_files: tuple[str, ...] = ()  # boards files to skip besides discovery.boards_file, under storage.data_dir
    request_delay_seconds: float = Field(default=1, ge=0)
    max_requests: int = Field(default=300, gt=0)
    rescan_days: int = Field(default=30, gt=0)
    error_retry_days: int = Field(default=7, gt=0)
    samples: int = Field(default=3, ge=0)


class CareerSiteDiscovery(_Section):
    request_delay_seconds: float = Field(ge=0)
    max_pages: int = Field(gt=0)


class LinkedInDetail(_Section):
    """Pacing of JobSpy's LinkedIn job-page reads."""

    delay_seconds: float = Field(default=6, ge=0)
    jitter_seconds: float = Field(default=3, ge=0)


class JdBackfill(_Section):
    """Filling pending JD from employers' official boards."""

    boards_file: str = "jd_boards.yaml"  # under storage.data_dir
    max_age_days: int = Field(default=14, gt=0)
    found_retry_days: int = Field(default=30, gt=0)
    miss_retry_days: int = Field(default=30, gt=0)
    request_delay_seconds: float = Field(default=1, ge=0)
    max_requests: int = Field(default=200, gt=0)


class JdCoverage(_Section):
    """The daily JD count per source and its warnings."""

    history_days: int = Field(default=7, gt=0)
    min_new: int = Field(default=5, gt=0)
    drop_ratio: float = Field(default=0.5, gt=0, le=1)


class SimplifyNewGrad(_Section):
    """The SimplifyJobs New-Grad list."""

    enabled: bool = True
    url: str = "https://raw.githubusercontent.com/SimplifyJobs/New-Grad-Positions/dev/.github/scripts/listings.json"
    max_age_days: int = Field(default=7, gt=0)


class LinkedInAlerts(_Section):
    """LinkedIn job alert emails the host reads from Gmail."""

    enabled: bool = True
    gmail_query: str = "from:jobalerts-noreply@linkedin.com newer_than:2d"


class Discovery(_Section):
    timeout_seconds: float
    boards_file: str
    untagged_batch: int
    full_text_chars: int
    applypilot_dir: str
    enrich_limit: int
    proxy_env: str
    show_browser_window: bool = False  # smartextract's second read of a thin page; True: a visible window
    avature: AvatureDiscovery
    career_sites: CareerSiteDiscovery = CareerSiteDiscovery(request_delay_seconds=2, max_pages=5)  # older workspaces
    smartrecruiters: SmartRecruitersDiscovery = SmartRecruitersDiscovery()
    registry_scan: RegistryScan = RegistryScan()
    linkedin_detail: LinkedInDetail = LinkedInDetail()
    jd_backfill: JdBackfill = JdBackfill()
    jd_coverage: JdCoverage = JdCoverage()
    simplify_newgrad: SimplifyNewGrad = SimplifyNewGrad()
    linkedin_alerts: LinkedInAlerts = LinkedInAlerts()


class BigCompanies(_Section):
    """The standalone big-company track."""

    config_file: str = "big_companies.yaml"  # under storage.data_dir
    db_path: str = "data/local/big_companies.sqlite"
    html: str = "data/local/apply/big-companies.html"
    judge_daily: int = Field(default=30, ge=0)
    judge_batch: int = Field(default=10, gt=0)
    judge_chars: int = Field(default=3000, gt=0)
    model: str = "haiku"
    stale_days: int = Field(default=14, gt=0)


class Tagging(_Section):
    daily_budget: int
    backfill_dimensions: list[str]


class HardReview(_Section):
    every_days: int


class ApplyList(_Section):
    agreement_window_days: int = Field(gt=0)
    shown: int = Field(gt=0)
    dir: str


class Duplicates(_Section):
    shingle_words: int = Field(gt=0)
    overlap: float = Field(gt=0, le=1)


class ApplyMCP(_Section):
    playwright: str  # npm package with a pinned version (ApplyPilot runs @latest)
    gmail: str


class ApplyGmail(_Section):
    enabled: bool = True
    oauth_path: str = "~/.gmail-mcp/gcp-oauth.keys.json"
    credentials_path: str = "~/.gmail-mcp/credentials.json"
    timeout_seconds: float = Field(default=15, gt=0)
    # A health check must never select messages, even through a configuration edit.
    probe_query: Literal["after:2100/01/01 before:2000/01/01"] = "after:2100/01/01 before:2000/01/01"


class CoverLetterRules(_Section):
    min_words: int = Field(gt=0)
    max_words: int = Field(gt=0)
    max_attempts: int = Field(gt=0)
    read_chars: int = Field(gt=0)


class ApplyDone(_Section):
    """The done standard that apply_stats checks a week against."""

    weekly_target: int = Field(gt=0)  # successful submissions a week
    success_rate: float = Field(gt=0, le=1)  # submitted / (submitted + not submitted)
    allowed: list[str]  # failure categories that are fine (apply_fill.CATEGORIES)


class ApplyWatchdog(_Section):
    """Every wait of an apply step has a limit."""

    stall_seconds: float = Field(gt=0)  # an agent silent this long is stalled: it and its processes are ended
    drain_seconds: float = Field(gt=0)  # after the agent quits, how long its last output may still take
    read_seconds: float = Field(gt=0)  # one read of a tab by code (read back, the glance before a resume)
    interval_seconds: float = Field(gt=0)  # how often the agent's processes and the applying Chrome are looked at
    down_after: int = Field(gt=0)  # looks in a row without an answer before the applying Chrome counts as gone


class ApplyGateWait(_Section):
    """How a live re-run of the gate list waits for the user at each gate."""

    timeout_seconds: float = Field(gt=0)  # one wait for the user to clear a gate in its tab
    poll_seconds: float = Field(gt=0)  # how often the wait looks for a reply, a closed tab or a received page
    max_waits: int = Field(gt=0)  # waits for one job in one re-run; one more gate counts as not cleared in time


class ApplyLiveness(_Section):
    """The check before an apply step opens a browser for a job. The defaults repeat
    configs/default.yaml for workspaces whose settings.yaml predates this section."""

    enabled: bool = True
    timeout_seconds: float = Field(default=10, gt=0)
    request_delay_seconds: float = Field(default=2, ge=0)
    max_body_bytes: int = Field(default=2_000_000, gt=0)
    user_agent: str = (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/130.0.0.0 Safari/537.36"
    )
    skip_hosts: list[str] = Field(default_factory=lambda: ["linkedin.com", "indeed.com"])
    closed_statuses: list[int] = Field(default_factory=lambda: [404, 410])
    closed_query_keys: list[str] = Field(default_factory=lambda: ["error"])
    closed_phrases: list[str] = Field(
        default_factory=lambda: [
            "no longer accepting applications",
            "this position has been filled",
            "job is no longer available",
            "position is no longer available",
            "posting is no longer available",
            "this job has expired",
            "job posting has expired",
            "this job is closed",
            "job you are looking for is no longer",
        ]
    )


class Apply(_Section):
    browser_executable: str | None = None
    browser_headless: bool = False
    browser_lock_seconds: float = Field(default=5, gt=0)
    browser_start_seconds: float = Field(default=20, gt=0)
    applicant_dir: str
    batch_size: int = Field(gt=0)
    review_first: int = Field(ge=0)
    model: str
    job_timeout_seconds: int = Field(gt=0)
    letters_dir: str
    logs_dir: str
    cover_letter: CoverLetterRules
    mcp: ApplyMCP
    gmail: ApplyGmail = Field(default_factory=ApplyGmail)
    blocked_origins: list[str]
    builtin_tools: str
    file_tools: str
    permission_mode: str
    allowed_tools: list[str]
    disallowed_tools: list[str]
    chrome_profile_strip: list[str]
    done: ApplyDone
    notify: bool  # a macOS notification when a step ends and jobs wait for the user
    watchdog: ApplyWatchdog
    gate_wait: ApplyGateWait
    liveness: ApplyLiveness = Field(default_factory=ApplyLiveness)


class FormFill(_Section):
    """The form-fill module; its model and timeout are apply.*'s."""

    verification_code_max_age_seconds: float = Field(default=300, gt=0)
    dir: str  # under storage.data_dir: runs/<run>/<job>/ and the run's feasibility.md
    recordings_dir: str  # under dir: recordings/<recording id>/
    answers_file: str  # under apply.applicant_dir
    checklist_file: str  # under apply.applicant_dir
    lists_dir: str  # under dir: the job lists, /apply's one per step
    disallowed_tools: list[str]  # refused on top of apply.disallowed_tools
    checkpoint_timeout_seconds: float  # a checkpoint call answers within this
    watch_interval_seconds: float  # the background read of the job's tabs
    stuck_after: int  # filled checkpoints in a row on one page before it says stop
    network_max_mb: int  # the first page's network record stops growing here


class OpenAnswerPairs(_Section):
    """Draft/final pairs. The two limits are provisional until real pairs exist."""

    dir: str = "open-answers/pairs"  # under storage.data_dir, one JSON file per pair
    rewritten_above: float = Field(default=0.5, ge=0, le=1)  # a change above it is a rewrite, at most it an edit
    ask_reason_above: float = Field(default=0.5, ge=0, le=1)  # a change above it gets the reason question


class OpenAnswerWatch(_Section):
    """How code watches a filled tab for the applicant's final."""

    timeout_seconds: float | None = Field(default=None, gt=0)  # one watch at most; null (default): while pairs wait
    poll_seconds: float = Field(default=5, gt=0)  # each tab is read once every poll
    read_seconds: float = Field(default=30, gt=0)  # one read at most (a dialog left open holds a read)


class OpenAnswerTarget(_Section):
    """Desired routing metadata only. No address, session, permission or connection."""

    worktree: Literal["current"] = "current"
    session: Literal["new_background_chat"] = "new_background_chat"
    # A previously packaged project label only identifies the material source, never a session address.
    materials_project: str = Field(min_length=1, validation_alias=AliasChoices("materials_project", "project"))
    provider: str = Field(min_length=1)
    model: str = Field(min_length=1)
    effort: str = Field(min_length=1)


class OpenAnswerNeon(_Section):
    """The verified open-question channel of Qianqian mode: the material source's
    script runs one new headless conversation per question on the configured harness and model; the harness's own
    run record proves model and conversation (agy's run log, or Claude Code's session transcript)."""

    harness: Literal["antigravity", "claude_code"] = "antigravity"
    script: str = "scripts/neon_open_answer.sh"  # relative to the material source's root
    model: str = "gemini-4-neon"  # what the script asks the harness for, as receipt.json records it
    effort: str = "xhigh"
    dir: str = "open-answers/neon"  # under storage.data_dir: one folder per job and request
    timeout_seconds: float = Field(default=900, gt=0)
    # antigravity only
    agy: str = "~/.local/bin/agy"
    logs: str = "~/.gemini/antigravity-cli/log"  # agy writes one log per run here
    resolved: str = "gemini-4-neon-xhigh"  # the model agy's log must show the request resolved to
    label: str = "Gemini 4 Neon (XHigh)"  # and the label it selected
    # claude_code only
    claude: str = "~/.local/bin/claude"
    transcripts: str = "~/.claude/projects"  # Claude Code keeps one transcript per session under a project folder


class OpenAnswers(_Section):
    """The applicant's open-answer bank; the file is named in applicant.yaml."""

    max_chars: int = Field(default=16000, gt=0)  # the section the accepted entries make; over it: a problem, never cut
    target: OpenAnswerTarget | None = None
    neon: OpenAnswerNeon = OpenAnswerNeon()
    pairs: OpenAnswerPairs = OpenAnswerPairs()
    watch: OpenAnswerWatch = OpenAnswerWatch()


class TailorEvaluator(_Section):
    """The isolated evaluator process."""

    host: Literal["auto", "claude", "codex"] = "auto"  # auto: the first host whose isolation probe passes
    claude_bin: str | None = None  # None: `claude` on PATH, else ~/.local/bin/claude
    model: str | None = None  # None: the CLI's default model
    max_budget_usd: float = Field(default=1.0, gt=0)  # per evaluation (Claude's --max-budget-usd)
    timeout_seconds: float = Field(default=600, gt=0)


class ResumeTailor(_Section):
    """Tailoring a resume to one job; the applicant's settings file is named in
    applicant.yaml."""

    dir: str = "resume-tailor"  # under storage.data_dir (git-ignored)
    max_evaluations_per_run: int = Field(default=12, gt=0)  # reached: the verdict asks the user
    read_chars: int = Field(default=12000, gt=0)  # get_tailor_file returns long files in parts of this size
    tectonic: str | None = None  # None: found on PATH; same for the poppler programs below
    pdfinfo: str | None = None
    pdftoppm: str | None = None
    pdftotext: str | None = None
    evaluator: TailorEvaluator = TailorEvaluator()


class LLM(_Section):
    provider: Literal["host", "fake", "anthropic", "openai_compatible"]
    model: str | None
    api_key_env: str | None


class Storage(_Section):
    db_path: str
    data_dir: str


class Settings(_Section):
    execution_mode: Literal["legacy", "local_only"] = "legacy"

    scoring: Scoring
    daily: Daily
    analysis: Analysis
    discovery: Discovery
    big_companies: BigCompanies = BigCompanies()
    tagging: Tagging
    hard_review: HardReview
    apply_list: ApplyList
    duplicates: Duplicates
    apply: Apply
    form_fill: FormFill
    open_answers: OpenAnswers = OpenAnswers()  # optional: older workspace settings lack it
    resume_tailor: ResumeTailor = ResumeTailor()  # optional: older workspace settings lack it
    llm: LLM
    storage: Storage
    runtime: dict | None = None

    @field_validator("runtime")
    @classmethod
    def validate_runtime(cls, value: dict | None) -> dict | None:
        from .runtime.config import effective_runtime

        effective_runtime(value)
        return value

    @classmethod
    def load(cls, path: str | Path) -> "Settings":
        from .workspace import MARKER, load_workspace

        original = Path(path).expanduser().absolute()
        parent = original.parent.resolve()
        if (parent / MARKER).exists() or (parent / MARKER).is_symlink():
            from .domain import InvariantError

            if original.name != "settings.yaml" or original.is_symlink():
                raise InvariantError("Marked workspace requires a regular canonical settings.yaml")
            return load_workspace(parent)
        path = original.resolve()
        if not path.is_file():
            raise FileNotFoundError(f"Configuration does not exist: {path}")
        if (path.parent / MARKER).exists():
            if path.name != "settings.yaml":
                from .domain import InvariantError

                raise InvariantError("Marked workspace requires its canonical settings.yaml")
            return load_workspace(path.parent)
        settings = cls.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))
        if settings.execution_mode == "local_only":
            from .domain import InvariantError

            raise InvariantError("Local-only configuration requires an initialized workspace")
        settings.validate_storage_boundary()
        return settings

    def validate_storage_boundary(self, *extra_paths: str | Path) -> None:
        """Legacy settings cannot reopen marked workspace storage as unrestricted."""
        if self.execution_mode != "legacy":
            return
        from .domain import InvariantError
        from .workspace import MARKER

        for value in (self.storage.data_dir, self.storage.db_path, *extra_paths):
            path = Path(value).expanduser().resolve()
            for ancestor in (path, *path.parents):
                marker = ancestor / MARKER
                if marker.exists() or marker.is_symlink():
                    raise InvariantError(
                        f"Legacy configuration addresses a marked workspace at {ancestor}; use --workspace"
                    )

    def require_external(self, operation: str, *paths: str | Path) -> None:
        from .domain import InvariantError

        self.validate_storage_boundary(*paths)
        if self.execution_mode == "local_only":
            raise InvariantError(f"This local-only workspace disables {operation}")
