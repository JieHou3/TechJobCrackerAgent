"""Settings loaded from configs/*.yaml. No parameter has a default in code."""

from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class _Section(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Scoring(_Section):
    level_points: dict[Literal["strong_avoid", "avoid", "prefer", "strong_prefer"], float]
    recommend_threshold: float
    salary_below_floor_penalty: float
    salary_compare: Literal["max", "min"]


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


class DiscoverySchedule(_Section):
    timezone: str = "America/Los_Angeles"
    start_hour: int = Field(default=8, ge=0, le=23)
    end_hour: int = Field(default=20, ge=0, le=23)
    default_interval_minutes: int = Field(default=120, ge=30, le=1440, multiple_of=30)
    priority_budget_seconds: int = Field(default=600, ge=1, le=1200)
    budget_seconds: int = Field(default=1200, ge=10, le=1200)
    host_gap_seconds: float = Field(default=2, ge=0, le=60)

    @model_validator(mode="after")
    def valid_window(self):
        from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

        try:
            ZoneInfo(self.timezone)
        except ZoneInfoNotFoundError as error:
            raise ValueError("Discovery schedule requires a valid IANA timezone") from error
        if self.start_hour > self.end_hour:
            raise ValueError("Discovery schedule cannot cross midnight")
        return self


class Discovery(_Section):
    curated_refresh: bool = False
    curated_max_rejection_fraction: float = Field(default=0.01, ge=0, le=1)
    curated_second_hour: int = Field(default=14, ge=0, le=23)
    claim_seconds: int = Field(default=1800, ge=60, le=86400)
    eligibility_snapshot_seconds: int = Field(default=86400, ge=60)
    schedule: DiscoverySchedule = Field(default_factory=DiscoverySchedule)
    timeout_seconds: float
    boards_file: str
    untagged_batch: int
    full_text_chars: int
    applypilot_dir: str
    enrich_limit: int
    proxy_env: str
    show_browser_window: bool = False  # smartextract's second read of a thin page; True: a visible window
    avature: AvatureDiscovery
    missing_grace_minutes: int = Field(default=30, ge=30)
    incremental_detail_limit: int = Field(default=10, ge=0, le=100)
    incremental_lever_max_pages: int = Field(default=50, ge=1, le=100)
    incremental_workday_max_pages: int = Field(default=100, ge=1, le=250)
    incremental_workday_delay_seconds: float = Field(default=0.5, ge=0, le=10)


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
    """The done standard (spec section 9) that apply_stats checks a week against."""

    weekly_target: int = Field(gt=0)  # successful submissions a week
    success_rate: float = Field(gt=0, le=1)  # submitted / (submitted + not submitted)
    allowed: list[str]  # failure categories that are fine (apply_fill.CATEGORIES)


class ApplyWatchdog(_Section):
    """Every wait of an apply step has a limit (spec section 10 items 107, 108, 114)."""

    stall_seconds: float = Field(gt=0)  # an agent silent this long is stalled: it and its processes are ended
    drain_seconds: float = Field(gt=0)  # after the agent quits, how long its last output may still take
    read_seconds: float = Field(gt=0)  # one read of a tab by code (read back, the glance before a resume)
    interval_seconds: float = Field(gt=0)  # how often the agent's processes and the applying Chrome are looked at
    down_after: int = Field(gt=0)  # looks in a row without an answer before the applying Chrome counts as gone


class ApplyGateWait(_Section):
    """How a live re-run of the gate list waits for the user at each gate (spec section 10 items 119, 121)."""

    timeout_seconds: float = Field(gt=0)  # one wait for the user to clear a gate in its tab
    poll_seconds: float = Field(gt=0)  # how often the wait looks for a reply, a closed tab or a received page
    max_waits: int = Field(gt=0)  # waits for one job in one re-run; one more gate counts as not cleared in time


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
    notify: bool  # a macOS notification when a step ends and jobs wait for the user (spec 4.10 item 10)
    watchdog: ApplyWatchdog
    gate_wait: ApplyGateWait


class FormFill(_Section):
    """The form-fill module (specs/form-fill.md); its model and timeout are apply.*'s."""

    verification_code_max_age_seconds: float = Field(default=300, gt=0)
    dir: str  # under storage.data_dir: runs/<run>/<job>/ and the run's feasibility.md
    recordings_dir: str  # under dir: recordings/<recording id>/ (spec 6.2)
    answers_file: str  # under apply.applicant_dir
    checklist_file: str  # under apply.applicant_dir
    lists_dir: str  # under dir: the job lists, /apply's one per step (spec section 10 item 87)
    disallowed_tools: list[str]  # refused on top of apply.disallowed_tools
    checkpoint_timeout_seconds: float  # a checkpoint call answers within this (spec 6.1 item 3)
    watch_interval_seconds: float  # the background read of the job's tabs (spec 4.2)
    stuck_after: int  # filled checkpoints in a row on one page before it says stop (spec 4.2)
    network_max_mb: int  # the first page's network record stops growing here (spec 6.2)


class OpenAnswerPairs(_Section):
    """Draft/final pairs (specs/open-answers.md 4.6). The two limits are provisional until real pairs exist (its
    section 6, question 3)."""

    dir: str = "open-answers/pairs"  # under storage.data_dir, one JSON file per pair
    rewritten_above: float = Field(default=0.5, ge=0, le=1)  # a change above it is a rewrite, at most it an edit
    ask_reason_above: float = Field(default=0.5, ge=0, le=1)  # a change above it gets the reason question


class OpenAnswerWatch(_Section):
    """How code watches a filled tab for the applicant's final (specs/open-answers.md 4.6, item 2)."""

    timeout_seconds: float | None = Field(default=None, gt=0)  # one watch at most; null (default): while pairs wait
    poll_seconds: float = Field(default=5, gt=0)  # each tab is read once every poll
    read_seconds: float = Field(default=30, gt=0)  # one read at most (a dialog left open holds a read)


class OpenAnswers(_Section):
    """The applicant's open-answer bank (specs/open-answers.md); the file is named in applicant.yaml."""

    max_chars: int = Field(default=16000, gt=0)  # the section the accepted entries make; over it: a problem, never cut
    pairs: OpenAnswerPairs = OpenAnswerPairs()
    watch: OpenAnswerWatch = OpenAnswerWatch()


class TailorEvaluator(_Section):
    """The isolated evaluator process (specs/resume-tailor.md section 5)."""

    host: Literal["auto", "claude", "codex"] = "auto"  # auto: the first host whose isolation probe passes
    claude_bin: str | None = None  # None: `claude` on PATH, else ~/.local/bin/claude
    model: str | None = None  # None: the CLI's default model
    max_budget_usd: float = Field(default=1.0, gt=0)  # per evaluation (Claude's --max-budget-usd)
    timeout_seconds: float = Field(default=600, gt=0)


class ResumeTailor(_Section):
    """Tailoring a resume to one job (specs/resume-tailor.md); the applicant's settings file is named in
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
        validate_legacy_paths(self.storage.data_dir, self.storage.db_path, *extra_paths)

    def require_external(self, operation: str, *paths: str | Path) -> None:
        from .domain import InvariantError

        self.validate_storage_boundary(*paths)
        if self.execution_mode == "local_only":
            raise InvariantError(f"R1 local-only workspace: {operation} is disabled pending R4/R5")


def validate_legacy_paths(*paths: str | Path) -> None:
    from .domain import InvariantError
    from .workspace import MARKER

    for value in paths:
        path = Path(value).expanduser().resolve()
        for ancestor in (path, *path.parents):
            marker = ancestor / MARKER
            if marker.exists() or marker.is_symlink():
                raise InvariantError(
                    f"Legacy configuration addresses a marked workspace at {ancestor}; use --workspace"
                )
