"""State and replaceable adapters for one tool server. A second server owns its own runs."""

import time
from collections.abc import Callable
from datetime import date
from pathlib import Path

import httpx

from ..applications.application_files import ApplicationFiles
from ..config import Settings
from ..domain import InvariantError
from ..intent.engine import Engine
from ..intent.llm import NoModelClient
from ..store import Store


def _day(day: str | None) -> str:
    """A YYYY-MM-DD date (today by default); it also names files, so nothing else gets through."""
    if day is None:
        return date.today().isoformat()
    try:
        return date.fromisoformat(day).isoformat()
    except ValueError as error:
        raise InvariantError(f"day must be a date like 2026-10-14, not {day!r}") from error


def _running(run: dict | None) -> bool:
    return run is not None and run["status"] == "running"


APPROVED_VIA = "delegated_coordinator"


class ToolContext:
    """Per-server state. Toolbox supplies the guarded callbacks for nested public calls."""

    boards_status: Callable[[], dict]
    discovery_status: Callable[[], dict]
    form_fill_status: Callable[[], dict]
    get_apply_setup: Callable[..., dict]

    def __init__(
        self,
        settings: Settings,
        store: Store,
        data_dir: Path | None = None,
        http_client: httpx.Client | None = None,
    ):
        settings.validate_storage_boundary(store.path, data_dir or settings.storage.data_dir)
        if settings.execution_mode == "local_only":
            from intent_job_agent.workspace import validate_paths

            root = Path(settings.storage.data_dir).resolve()
            validate_paths(root, settings)
            if store.path != Path(settings.storage.db_path) or (data_dir and Path(data_dir).resolve() != root):
                raise InvariantError("Local-only workspace/store paths disagree")
        self.settings = settings
        self.store = store
        # Configured paths stay relative (portable); at run time they are absolute.
        self.data_dir = Path(data_dir or settings.storage.data_dir).resolve()
        self.http_client = http_client  # None: each fetch opens its own client
        self._discovery: dict | None = None  # the current or last ApplyPilot discovery run
        self._boards: dict | None = None  # the current or last fetch_boards run
        self._apply_run: dict | None = None  # the current or last apply step
        self.apply_runner = None  # None: Chrome + Claude Code (apply_bridge.ChromeRunner); tests pass a fake
        self.liveness_check = None  # None: liveness.Checker over HTTP, one per apply step; tests pass a fake
        self.letter_renderer = None  # None: headless Chrome (apply_bridge.render_letter_pdf)
        self.tailor_programs = None  # None: tectonic + poppler (resume_tailor.render.Programs); tests pass a fake
        self.tailor_runner = None  # None: the evaluator CLI as a subprocess; tests pass a fake
        self.apply_in_background = True
        self._form_fill_run: dict | None = None  # the current or last form-fill run
        self.form_fill_runner = None  # None: Chrome + Claude Code (form_fill.runner.FormFillRunner); tests pass a fake
        self.form_fill_in_background = True
        self.notifier = None  # None: a macOS notification when apply.notify is on (notify.mac); tests pass a fake
        self.clock = time.monotonic  # the waits of a live re-run of the gate list and of
        self.sleep = time.sleep  # the watch of filled tabs; tests pass fakes
        self._watch: dict | None = None  # the current or last watch of filled tabs for the applicant's finals
        self.watch_in_background = True
        self._me: tuple[int, str] | None = None  # this tool server's pid and start time
        self.engine = Engine(store, settings, NoModelClient())

    @property
    def files(self) -> ApplicationFiles:
        return ApplicationFiles(self.settings, self.store, self.data_dir)


def resuming_jobs(box: ToolContext) -> set[str]:
    """The jobs of the resume running now."""
    run = box._apply_run
    if not _running(run) or run["phase"] != "resume":
        return set()
    return {item["job_id"] for item in run["jobs"]}
