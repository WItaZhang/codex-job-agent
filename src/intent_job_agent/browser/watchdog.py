"""Keeping an apply step from hanging.

- The process table (`ps`), an agent's process tree and how to end all of it: its process group, and every
  descendant seen while it ran, told apart by pid and start time, even after it left the group or lost its parent.
- `LIVE`: the agent run in progress in this process (one applying Chrome, so one at a time), so apply_status can say
  when it last wrote anything and stop_applying can stop it.
- `follow`: feed an agent its instructions and read its output line by line until it ends, with a limit on every wait.
- `own_driver`, `kill_drivers`: the Playwright driver a read started, ended when the read runs out of time.
- `me`, `alive`, `kill_orphans`: which tool server runs a step, whether it still does, and the agents one that
  stopped left behind.
"""

import os
import select
import signal
import subprocess
import sys
import threading
import time
from dataclasses import dataclass

from . import BrowserIdentityLost


@dataclass(frozen=True)
class Proc:
    pid: int
    ppid: int
    pgid: int
    started: str  # ps lstart: with the pid, it tells a process apart from a later one given the same pid
    command: str


def processes() -> dict[int, Proc]:
    """Every process: pid, parent, process group, start time and command line. The start time is written the same
    way whatever the caller's locale and time zone, so two tool servers read the same process the same way; command
    lines read as written, in UTF-8. Raises SubprocessError when ps fails or its list leaves out this very
    process: such a list says nothing."""
    env = {k: v for k, v in os.environ.items() if k != "LANG" and not k.startswith("LC_")}
    # Darwin accepts UTF-8; Linux procps needs the supported C.UTF-8 locale name.
    ctype = "C.UTF-8" if sys.platform.startswith("linux") else "UTF-8"
    result = subprocess.run(
        ["ps", "-A", "-ww", "-o", "pid=,ppid=,pgid=,lstart=,command="],
        capture_output=True,
        timeout=10,
        env={**env, "LC_TIME": "C", "LC_CTYPE": ctype, "TZ": "UTC"},
    )
    if result.returncode != 0:
        raise subprocess.SubprocessError(f"ps exited with {result.returncode}")
    table = {}
    for line in result.stdout.decode("utf-8", errors="replace").split("\n"):
        parts = line.split(maxsplit=3)
        if len(parts) < 4 or not all(part.isdigit() for part in parts[:3]):
            continue
        rest = parts[3]  # lstart is always 24 characters ("Tue Oct 21 18:37:30 2026"), then the command
        pid, ppid, pgid = (int(part) for part in parts[:3])
        table[pid] = Proc(pid, ppid, pgid, rest[:24], rest[24:].strip())
    if os.getpid() not in table:
        raise subprocess.SubprocessError("ps did not list this process")
    return table


def descendants(root: int, table: dict[int, Proc]) -> set[int]:
    children: dict[int, list[int]] = {}
    for proc in table.values():
        children.setdefault(proc.ppid, []).append(proc.pid)
    found, todo = set(), [root]
    while todo:
        for child in children.get(todo.pop(), []):
            if child not in found and child != root:
                found.add(child)
                todo.append(child)
    return found


def _kill(pid: int) -> bool:
    try:
        os.kill(pid, signal.SIGKILL)
        return True
    except (ProcessLookupError, PermissionError):
        return False


def me() -> tuple[int, str]:
    """This process: its pid and start time (a tool server, as the apply_running table names it). Raises
    SubprocessError when ps cannot tell."""
    pid = os.getpid()
    return pid, processes()[pid].started


def alive(pid: int, started: str) -> bool:
    """Whether the process with this pid and start time still runs. Only a process list that could be read, or then
    the system itself, can say it is gone; when ps fails, or the list leaves the pid out while the system still has
    it, the process counts as alive."""
    try:
        proc = processes().get(int(pid))
    except (OSError, subprocess.SubprocessError):
        return True  # cannot tell: never treat a live tool server as gone
    if proc is not None:
        return proc.started == started  # the same pid with another start time is another process
    try:
        os.kill(int(pid), 0)
    except ProcessLookupError:
        return False
    except OSError:  # PermissionError: it exists, under another user
        return True
    return True


def kill_agent(pid: int | None, started: str | None) -> list[int]:
    """End an agent a stopped tool server recorded: its process group (it leads one) and
    everything it started, only while that pid is still the same process (its start time)."""
    if not pid or not started:
        return []
    try:
        table = processes()
    except (OSError, subprocess.SubprocessError):
        return []
    if pid not in table or table[pid].started != started:
        return []
    found = descendants(pid, table) | {pid}
    try:
        os.killpg(pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass
    return sorted(p for p in found if _kill(p))


def kill_orphans(marks) -> list[int]:
    """End the agents a stopped tool server left behind, with everything they started:
    processes whose parent is now the system (1) and whose command line holds one of `marks` (this data folder's
    MCP configs). Another live tool server's agents have that server as their parent."""
    try:
        table = processes()
    except (OSError, subprocess.SubprocessError):
        return []
    left = {p.pid for p in table.values() if p.ppid == 1 and any(mark in p.command for mark in marks)}
    found = set(left)
    for pid in left:
        found |= descendants(pid, table)
        try:
            os.killpg(pid, signal.SIGKILL)  # an agent leads its own process group (start_new_session)
        except (ProcessLookupError, PermissionError):
            pass
    return sorted(pid for pid in found if _kill(pid))


def children() -> set[tuple[int, str]]:
    """This process's child processes now, as (pid, start time)."""
    me = os.getpid()
    try:
        return {(p.pid, p.started) for p in processes().values() if p.ppid == me}
    except (OSError, subprocess.SubprocessError):
        return set()


def identify(pids) -> set[tuple[int, str]]:
    """These processes as (pid, start time), the ones that run."""
    try:
        table = processes()
    except (OSError, subprocess.SubprocessError):
        return set()
    return {(pid, table[pid].started) for pid in pids if pid in table}


def own_driver(playwright, before: set[tuple[int, str]]) -> set[tuple[int, str]]:
    """The driver process a sync Playwright just started, as (pid, start time): the one its connection talks to
    (Playwright 1.56), or else the drivers this process started since `before` (`children()` then)."""
    try:
        return identify([int(playwright._impl_obj._connection._transport._proc.pid)])
    except (AttributeError, TypeError, ValueError):
        me = os.getpid()
        try:
            table = processes()
        except (OSError, subprocess.SubprocessError):
            return set()
        return {
            (p.pid, p.started)
            for p in table.values()
            if p.ppid == me and (p.pid, p.started) not in before and "run-driver" in p.command
        }


def kill_drivers(drivers: set[tuple[int, str]]) -> list[int]:
    """End these Playwright drivers (pid and start time, so never another process given the same pid) with their
    descendants: a read stuck on a page that never answers fails once its own driver is gone, and no other thread's
    driver is touched."""
    try:
        table = processes()
    except (OSError, subprocess.SubprocessError):
        return []
    found = {pid for pid, started in drivers if pid in table and table[pid].started == started}
    for pid in list(found):
        found |= descendants(pid, table)
    return sorted(pid for pid in found if _kill(pid))


class Tree:
    """An agent and the processes it started. `scan` remembers every descendant (pid and start time) while the agent
    runs, so one that moved to its own session, or whose parent already quit, is still found when the run ends."""

    def __init__(self, pid: int):
        self.pid = pid
        self.started: str | None = None  # the agent's own start time, once seen
        self.seen: dict[int, str] = {}

    def scan(self) -> None:
        try:
            table = processes()
        except (OSError, subprocess.SubprocessError):
            return
        agent = table.get(self.pid)
        if agent is None or (self.started is not None and agent.started != self.started):
            return  # the agent is gone: its pid now belongs to someone else, or to no one
        self.started = agent.started
        for pid in descendants(self.pid, table):
            self.seen[pid] = table[pid].started

    def kill(self, alive: bool) -> list[int]:
        """SIGKILL the agent's process group (only while it is the agent's: `alive`, or a member seen before), then
        every descendant seen that is still the same process, and their descendants now. Returns the pids signalled."""
        try:
            table = processes()
        except (OSError, subprocess.SubprocessError):
            table = {}
        same = {pid for pid, started in self.seen.items() if pid in table and table[pid].started == started}
        if alive or any(table[pid].pgid == self.pid for pid in same):
            try:
                os.killpg(self.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
        agent = table.get(self.pid)
        if agent is not None and agent.started == self.started:
            same |= descendants(self.pid, table)
        for pid in list(same):
            same |= descendants(pid, table)
        return sorted(pid for pid in same if _kill(pid))


class Live:
    """The agent run in progress in this process: which job, its mode, when it started and last wrote anything, its
    state ("starting": set up, its agent not started yet; "alive"; "ended") and a stop signal. The last run's job and
    end time stay until the next one begins. A stop asked for a job whose agent has not been set up yet is kept for
    it (`begin`)."""

    def __init__(self):
        self._lock = threading.Lock()
        self._run: dict | None = None
        self._armed: str | None = None  # the job a stop was asked for before its agent was set up
        self._listener = None  # told the pid of each agent that starts (the step thread records it)

    def listen(self, listener) -> None:
        """`listener(pid)` is called, in the thread that starts it, for each agent that starts; None: nobody."""
        with self._lock:
            self._listener = listener

    def spawned(self, stop: threading.Event, pid: int) -> None:
        """The agent of the run whose stop signal is `stop` started as `pid`."""
        with self._lock:
            listener = self._listener if self._run is not None and self._run["stop"] is stop else None
            if listener is not None:
                self._run["pid"] = pid
        if listener is not None:
            listener(pid)

    def begin(self, job_id: str, mode: str) -> threading.Event:
        """A job's agent is being set up, not started yet; its stop signal is already set when a stop was asked."""
        stop = threading.Event()
        now = time.time()
        with self._lock:
            if self._armed == job_id:
                stop.set()
                self._armed = None
            self._run = {"job_id": job_id, "mode": mode, "started": now, "last": now, "state": "starting", "stop": stop}
        return stop

    def launch(self, stop: threading.Event) -> bool:
        """A stop before launch cancels either mode. After launch an auto-submitting agent finishes."""
        with self._lock:
            run = self._run
            if run is None or run["stop"] is not stop or stop.is_set():
                return False
            run.update(state="alive", last=time.time())
            return True

    def start_process(self, stop, factory):
        """Stop and Popen are serialized. A permitted launch cannot race a prelaunch stop."""
        with self._lock:
            run = self._run
            if run is None or run["stop"] is not stop or stop.is_set():
                return None
            proc = factory()
            run.update(state="alive", last=time.time(), pid=proc.pid)
            return proc

    def touch(self) -> None:
        with self._lock:
            if self._run is not None and self._run["state"] == "alive":
                self._run["last"] = time.time()

    def end(self, stop: threading.Event) -> None:
        with self._lock:
            if self._run is not None and self._run["stop"] is stop:
                self._run.update(state="ended", last=time.time())

    def view(self) -> dict | None:
        with self._lock:
            if self._run is None:
                return None
            return {**{k: v for k, v in self._run.items() if k != "stop"}, "alive": self._run["state"] == "alive"}

    def stop(self, job_id: str, modes=("stop",)) -> str:
        """Stop `job_id`'s agent. "running": it runs in a mode not in `modes` (auto-submitting) and is left to finish;
        "stopped": it ran and is told to stop; "armed": it has not started, and now never will."""
        with self._lock:
            run = self._run
            if run is not None and run["job_id"] == job_id and run["state"] in ("starting", "alive"):
                if run["state"] == "alive" and run["mode"] not in modes:
                    return "running"
                run["stop"].set()
                return "stopped" if run["state"] == "alive" else "armed"
            self._armed = job_id
            return "armed"

    def disarm(self) -> None:
        """Forget a stop still waiting for its agent (the step it was asked in has ended)."""
        with self._lock:
            self._armed = None


LIVE = Live()


def _feed(pipe, data: bytes) -> None:
    """The agent's instructions, written from their own thread: an agent that never reads them cannot hold the run."""
    try:
        pipe.write(data)
        pipe.close()
    except (OSError, ValueError):  # the agent is gone or was ended; its run ends on its own terms
        pass


def follow(
    proc: subprocess.Popen,
    text: str,
    on_line,
    *,
    timeout: float,
    stall: float,
    drain: float,
    interval: float,
    stop: threading.Event | None = None,
    ticks=(),
) -> str | None:
    """Feed `text` to the agent and hand each line of its output to `on_line` until it ends. Returns why the run was
    cut short: "timeout" (`timeout` seconds in all), "stalled" (no output for `stall` seconds), "stopped" (`stop` was
    set), or None when it ended on its own: its output closed, or it quit and `drain` seconds passed (whatever still
    holds the output open is not the agent). `ticks` run every `interval` seconds, the first before any wait."""
    threading.Thread(target=_feed, args=(proc.stdin, text.encode("utf-8")), name="agent-input", daemon=True).start()
    fd = proc.stdout.fileno()
    start = last = time.monotonic()
    exited, next_tick, buffer, why = None, start, b"", None
    while True:
        now = time.monotonic()
        if now >= next_tick:
            for tick in ticks:
                try:
                    tick()
                except BrowserIdentityLost:  # identity failure has priority over user stop
                    return "browser_identity_lost"
                except Exception:
                    pass
            next_tick = time.monotonic() + interval
        if exited is None and proc.poll() is not None:
            exited = now
        if exited is not None:
            if now - exited >= drain:
                break
        elif stop is not None and stop.is_set():
            why = "stopped"
            break
        elif now - start >= timeout:
            why = "timeout"
            break
        elif now - last >= stall:
            why = "stalled"
            break
        ready, _, _ = select.select([fd], [], [], max(0.0, min(interval, next_tick - time.monotonic())))
        if not ready:
            continue
        chunk = os.read(fd, 65536)
        if not chunk:
            break
        last = time.monotonic()
        *lines, buffer = (buffer + chunk).split(b"\n")
        for line in lines:
            on_line(line.decode("utf-8", errors="replace") + "\n")
    if buffer:
        on_line(buffer.decode("utf-8", errors="replace"))
    return why
