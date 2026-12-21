"""Identify the owning process and prepare browser access shared across application workflows."""

import subprocess
from pathlib import Path

from ... import apply_bridge
from ...browser import watchdog
from ...domain import InvariantError
from ...form_fill import runner as form_fill
from ..context import ToolContext


def browser_settings(box: ToolContext):
    return box.settings.model_copy(
        update={
            "storage": box.settings.storage.model_copy(
                update={"data_dir": str(box.data_dir), "db_path": str(box.store.path)}
            )
        }
    )


def open_browser(box: ToolContext, applicant):
    """The applying Chrome as the form-fill module drives it: its tabs, and a glance at one of them."""
    return box.form_fill_runner or form_fill.FormFillRunner(
        box.data_dir, browser_settings(box), applicant.profile, applicant.apply_agent_read
    )


def process_owner(box: ToolContext) -> tuple[int, str]:
    """This tool server's pid and start time. Without them nothing may start or close
    an apply step: a server that cannot tell itself from another could close a live one's step."""
    if box._me is None:
        try:
            box._me = watchdog.me()
        except (OSError, subprocess.SubprocessError) as error:
            raise InvariantError(
                f"读不到进程表（ps：{error}），分不清哪个会话在投递：先不开始，也不收尾别的会话的一步"
            ) from None
    return box._me


def pairs_dir(box: ToolContext) -> Path:
    return box.data_dir / box.settings.open_answers.pairs.dir


def application_runner(box: ToolContext, applicant):
    return box.apply_runner or apply_bridge.ChromeRunner(
        box.data_dir, browser_settings(box), applicant.profile, applicant.apply_agent_read
    )
