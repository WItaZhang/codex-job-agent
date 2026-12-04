"""Issue #1, spec examples 3-6: on Windows a process's identity (pid and start time) comes from the system instead of
`ps`. The real Windows calls run only on Windows (public CI is Linux only; run this file there by hand); the dispatch
and comparison logic runs on every platform with a stand-in for those calls."""

import os
import re
import signal
import sqlite3
import subprocess
import sys

import pytest

from intent_job_agent import watchdog
from intent_job_agent.network_dreaming import Journal

LSTART = re.compile(r"^[A-Z][a-z]{2} [A-Z][a-z]{2} [ \d]\d \d{2}:\d{2}:\d{2} \d{4}$")  # as `ps -o lstart` writes it
ON_WINDOWS = pytest.mark.skipif(sys.platform != "win32", reason="real Windows process calls")
STARTED = "Tue Oct  1 18:37:30 2026"
OLD = "Mon Jan  1 00:00:00 2001"


def ps_must_not_run():
    raise AssertionError("ps must not run on Windows")


# --- the logic, with a stand-in for the Windows calls (every platform) -------------------------------------------


def test_windows_me_takes_its_start_time_from_the_system_not_ps(monkeypatch):
    """Spec example 3 (dispatch)."""
    monkeypatch.setattr(watchdog, "WINDOWS", True, raising=False)
    monkeypatch.setattr(watchdog, "processes", ps_must_not_run)
    monkeypatch.setattr(
        watchdog, "_windows_started", lambda pid: STARTED if pid == os.getpid() else None, raising=False
    )
    assert watchdog.me() == (os.getpid(), STARTED)


def test_windows_alive_compares_start_times_and_counts_what_it_cannot_tell_as_alive(monkeypatch):
    """Spec example 4 (logic): the same start time is the same process; another start time or no process is not;
    access denied (a stand-in) or any other failure to tell counts as alive, as a failed `ps` does elsewhere."""

    def started(pid):
        if pid == 300:
            raise PermissionError(13, "Access is denied")
        if pid == 400:
            raise OSError(31, "A device attached to the system is not functioning")
        return {100: STARTED}.get(pid)

    monkeypatch.setattr(watchdog, "WINDOWS", True, raising=False)
    monkeypatch.setattr(watchdog, "processes", ps_must_not_run)
    monkeypatch.setattr(watchdog, "_windows_started", started, raising=False)
    assert watchdog.alive(100, STARTED) is True
    assert watchdog.alive(100, OLD) is False
    assert watchdog.alive(200, STARTED) is False
    assert watchdog.alive(300, STARTED) is True
    assert watchdog.alive(400, STARTED) is True


def test_posix_me_and_alive_still_read_ps(monkeypatch):
    """Spec example 5: macOS and Linux keep reading `ps` (the existing watchdog tests cover the rest)."""
    table = {os.getpid(): watchdog.Proc(os.getpid(), 1, 1, STARTED, "python")}
    monkeypatch.setattr(watchdog, "WINDOWS", False, raising=False)
    monkeypatch.setattr(watchdog, "processes", lambda: table)
    monkeypatch.setattr(watchdog, "_windows_started", lambda pid: pytest.fail("Windows calls on POSIX"), raising=False)
    assert watchdog.me() == (os.getpid(), STARTED)
    assert watchdog.alive(os.getpid(), STARTED) is True
    assert watchdog.alive(os.getpid(), OLD) is False


def test_recover_keeps_a_live_run_and_interrupts_one_whose_start_time_differs(tmp_path, monkeypatch):
    """Spec example 6, with this platform's real process identity (the Windows calls when run on Windows)."""
    journal = Journal(tmp_path)
    live = journal.start("discovery")
    real_me = watchdog.me
    monkeypatch.setattr(watchdog, "me", lambda: (os.getpid(), OLD))
    stale = journal.start("discovery")
    monkeypatch.setattr(watchdog, "me", real_me)

    journal.recover()

    with journal.db() as db:
        status = {row["id"]: row["status"] for row in db.execute("SELECT id, status FROM executions")}
    assert status == {live: "running", stale: "interrupted"}


# --- the real Windows calls (Windows only) ------------------------------------------------------------------------


@ON_WINDOWS
def test_windows_me_is_a_stable_lstart_style_start_time_that_a_real_column_keeps(monkeypatch):
    """Spec example 3 (real calls): not `ps`; 24 characters, not a number, the same on every call, and unchanged
    through a REAL column (executions.birth), which would turn a number into a float."""
    monkeypatch.setattr(watchdog, "processes", ps_must_not_run)
    pid, started = watchdog.me()
    assert pid == os.getpid()
    assert len(started) == 24 and LSTART.match(started), started
    with pytest.raises(ValueError):
        float(started)
    assert watchdog.me() == (pid, started)
    db = sqlite3.connect(":memory:")
    db.execute("CREATE TABLE executions (birth REAL)")
    db.execute("INSERT INTO executions VALUES (?)", (started,))
    assert db.execute("SELECT birth FROM executions").fetchone()[0] == started


@ON_WINDOWS
def test_windows_alive_tells_live_exited_and_missing_processes_apart(monkeypatch):
    """Spec example 4 (real calls)."""
    monkeypatch.setattr(watchdog, "processes", ps_must_not_run)
    assert watchdog.alive(*watchdog.me()) is True
    assert watchdog.alive(os.getpid(), OLD) is False

    # In a Windows virtual environment python.exe may be a launcher that runs the interpreter as its own child, so the
    # interpreter reports its own pid, and the process this test holds a handle to is identified separately.
    code = "import time; from intent_job_agent import watchdog; print(*watchdog.me(), flush=True); time.sleep(60)"
    child = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, text=True)
    pid = None
    try:
        pid, started = child.stdout.readline().strip().split(" ", 1)
        assert LSTART.match(started), started
        assert watchdog.alive(int(pid), started) is True
        held = watchdog._windows_started(child.pid)
        assert held is not None and watchdog.alive(child.pid, held) is True
    finally:
        child.kill()
        child.wait()
        if pid is not None and int(pid) != child.pid:
            try:
                os.kill(int(pid), signal.SIGTERM)
            except OSError:
                pass
    assert watchdog.alive(child.pid, held) is False  # exited, while this process still holds its handle
    assert watchdog.alive(4294967292, started) is False  # no such process
