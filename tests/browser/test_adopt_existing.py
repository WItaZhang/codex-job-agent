"""External Chrome identities: fakes and a temporary empty Chromium; no user profiles or external sites."""

import io
import json
import os
import sqlite3
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from intent_job_agent import workspace
from intent_job_agent.browser import browser_session as bs
from intent_job_agent.browser import watchdog, websocket
from intent_job_agent.vendor.applypilot import config
from tests.support import settings


@pytest.fixture
def external(tmp_path, monkeypatch):
    root = tmp_path / "workspace"
    root.mkdir()
    profile = tmp_path / "Chrome Jobs"
    profile.mkdir()
    executable = tmp_path / "Google Chrome.app/Contents/MacOS/Google Chrome"
    executable.parent.mkdir(parents=True)
    executable.touch()
    cfg = settings()
    db = root / "coord.db"
    cfg = cfg.model_copy(update={"storage": cfg.storage.model_copy(update={"data_dir": str(root), "db_path": str(db)})})
    with sqlite3.connect(db) as conn:
        conn.execute("CREATE TABLE apply_running(id,owner_pid,owner_started,kind,run_id,batch_id,phase)")
    folder = root / "applicant"
    folder.mkdir()
    raw = {
        "profile": "profile.json",
        "resumes": [{"id": "main", "pdf": "main.pdf", "text": "main.md"}],
        "careful_companies": [],
        "chrome_user_data_dir": str(profile),
        "chrome_attach_only": True,
    }
    applicant = folder / "applicant.yaml"
    applicant.write_text(yaml.safe_dump(raw))
    pid = 1987654321
    procs = {
        pid: watchdog.Proc(
            pid, 1, pid, "browser-start", f"{executable} --user-data-dir={profile} --remote-debugging-port=9334"
        ),
        os.getpid(): watchdog.Proc(os.getpid(), 1, 1, "owner-start", "synthetic-server"),
    }
    monkeypatch.setattr(watchdog, "processes", lambda: procs)
    monkeypatch.setattr(watchdog, "alive", lambda pid, started: pid in procs and procs[pid].started == started)
    monkeypatch.setattr(config, "get_chrome_path", lambda: str(executable))
    monkeypatch.setattr(bs, "process_executable", lambda pid: str(executable), raising=False)
    argv = {pid: [str(executable), f"--user-data-dir={profile}", "--remote-debugging-port=9334"]}
    monkeypatch.setattr(bs, "process_arguments", lambda pid: argv[pid], raising=False)
    monkeypatch.setattr(bs.subprocess, "Popen", lambda *a, **k: pytest.fail("must not launch or open a window"))
    monkeypatch.setattr(bs.os, "kill", lambda *a, **k: pytest.fail("must not kill external browser"))
    w = SimpleNamespace(
        cfg=cfg,
        root=root,
        db=db,
        profile=profile,
        executable=executable,
        pid=pid,
        procs=procs,
        endpoint="ws://127.0.0.1:9334/devtools/browser/synthetic-guid",
        calls=[],
        connections=[],
        response_pid=pid,
        argv=argv,
        handshake=101,
        after_response=lambda: None,
        applicant=applicant,
        raw=raw,
        session=root / "browser/session.json",
    )

    class Socket:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def sendall(self, data):
            w.connections.append(data)

        def makefile(self, mode):
            return io.BytesIO(f"HTTP/1.1 {w.handshake} synthetic\r\n\r\n".encode())

    monkeypatch.setattr(bs.socket, "create_connection", lambda *a, **k: Socket())
    monkeypatch.setattr(websocket, "send", lambda sock, data: w.calls.append(json.loads(data)["method"]))

    def receive(reader):
        w.after_response()
        return json.dumps({"id": 1, "result": {"processInfo": [{"type": "browser", "id": w.response_pid}]}})

    monkeypatch.setattr(websocket, "receive", receive)
    return w


def adopt(w, **kwargs):
    return bs.adopt_existing(w.cfg, endpoint=kwargs.get("endpoint", w.endpoint), pid=kwargs.get("pid", w.pid))


def owner(w):
    with sqlite3.connect(w.db) as conn:
        conn.execute("INSERT INTO apply_running VALUES(1,?,'owner-start','step','run-1',NULL,NULL)", (os.getpid(),))


def test_adopt_fixed_port_without_activeport_is_readonly_and_idempotent(external):
    w = external
    binding = adopt(w)
    assert binding.external is True
    assert binding.executable == str(w.executable)
    assert binding.endpoint == w.endpoint
    assert binding.pid == w.pid
    assert binding.owner_pid == 0
    assert list(w.profile.iterdir()) == []
    assert w.calls == ["SystemInfo.getProcessInfo"]
    assert len(w.connections) == 1
    assert b"GET /devtools/browser/synthetic-guid " in w.connections[0]
    assert adopt(w).generation == binding.generation
    assert bs.inspect(w.cfg) == binding
    assert bs.open_instance(w.cfg) == binding
    owner(w)
    assert bs.ensure(w.cfg).generation == binding.generation


@pytest.mark.parametrize(
    "endpoint",
    [
        "http://127.0.0.1:9334",
        "ws://localhost:9334/devtools/browser/id",
        "ws://example.test:9334/devtools/browser/id",
        "ws://127.0.0.1:0/devtools/browser/id",
        "ws://127.0.0.1:99999/devtools/browser/id",
        "ws://user@127.0.0.1:9334/devtools/browser/id",
        "ws://127.0.0.1:9334/devtools/page/id",
        "ws://127.0.0.1:9334/devtools/browser/id?x=1",
        "ws://127.0.0.1:9334/devtools/browser/id#fragment",
        "ws://127.0.0.1:9334/devtools/browser/id\r\nX: evil",
    ],
)
def test_invalid_endpoint_is_rejected_before_connection(external, endpoint):
    with pytest.raises(bs.BrowserIdentityLost):
        adopt(external, endpoint=endpoint)
    assert not external.connections
    assert not external.session.exists()


@pytest.mark.parametrize(
    "bad", ["pid", "profile", "prefix", "duplicate", "executable", "cdp_pid", "guid", "pid_reused", "exit"]
)
def test_failed_adoption_preserves_old_record(external, monkeypatch, bad):
    w = external
    old = adopt(w)
    saved = w.session.read_bytes()
    pid = w.pid
    if bad == "pid":
        pid += 1
    elif bad in ("profile", "prefix", "duplicate"):
        command = w.argv[pid][1]
        if bad == "profile":
            command = command.replace(str(w.profile), str(w.profile.parent / "foreign"))
        elif bad == "prefix":
            command = command.replace(str(w.profile), str(w.profile) + "-foreign")
        else:
            w.argv[pid].append("--user-data-dir=/foreign")
        w.argv[pid][1] = command
    elif bad == "executable":
        monkeypatch.setattr(bs, "process_executable", lambda pid: "/foreign/Chrome")
    elif bad == "cdp_pid":
        w.response_pid += 1
    elif bad == "guid":
        w.handshake = 404
    elif bad == "pid_reused":
        w.after_response = lambda: w.procs.update({pid: replace(w.procs[pid], started="replacement")})
    else:
        w.after_response = lambda: w.procs.pop(pid)
    with pytest.raises(bs.BrowserIdentityLost):
        adopt(w, pid=pid)
    assert w.session.read_bytes() == saved
    assert bs.BrowserBinding.load(json.loads(saved)) == old
    assert list(w.profile.iterdir()) == []


@pytest.mark.parametrize(
    "state", ["missing", "corrupt", "dead", "reused", "profile", "managed", "mode_disabled", "endpoint"]
)
def test_attach_only_never_launches_on_missing_or_changed_identity(external, state):
    w = external
    binding = adopt(w)
    if state == "missing":
        w.session.unlink()
    elif state == "corrupt":
        w.session.write_text("broken")
    elif state == "dead":
        w.procs.pop(w.pid)
    elif state == "reused":
        w.procs[w.pid] = replace(w.procs[w.pid], started="replacement")
    elif state == "profile":
        other = w.profile.parent / "Other"
        other.mkdir()
        w.raw["chrome_user_data_dir"] = str(other)
        w.applicant.write_text(yaml.safe_dump(w.raw))
    elif state == "managed":
        w.session.write_text(json.dumps({**binding.dump(), "external": False}))
    elif state == "mode_disabled":
        w.raw["chrome_attach_only"] = False
        w.applicant.write_text(yaml.safe_dump(w.raw))
        w.procs.pop(w.pid)
    else:
        w.handshake = 404
    owner(w)
    for operation in (bs.ensure, bs.open_instance, bs.inspect):
        with pytest.raises(bs.BrowserIdentityLost):
            operation(w.cfg)


def test_configuration_must_be_persistent_before_adoption(external):
    w = external
    for update in ({"chrome_attach_only": False}, {"chrome_attach_only": True, "chrome_user_data_dir": None}):
        w.raw.update(update)
        w.applicant.write_text(yaml.safe_dump(w.raw))
        with pytest.raises(bs.BrowserIdentityLost):
            adopt(w)
    assert not w.session.exists()
    assert not w.connections


def test_adoption_refuses_coordinated_activity_without_altering_record(external):
    w = external
    adopt(w)
    saved = w.session.read_bytes()
    owner(w)
    w.calls.clear()
    with pytest.raises(bs.BrowserIdentityLost, match="activity|run"):
        adopt(w)
    assert not w.calls
    assert w.session.read_bytes() == saved


def test_activity_cannot_start_between_identity_probe_and_registration(external):
    w = external
    observed = []

    def competing_start():
        with sqlite3.connect(w.db, timeout=0) as conn:
            with pytest.raises(sqlite3.OperationalError, match="locked"):
                conn.execute("BEGIN IMMEDIATE")
        observed.append(True)

    w.after_response = competing_start
    adopt(w)
    assert observed == [True]
    owner(w)  # registration released the transaction


def test_new_registration_keeps_old_generation_unusable(external):
    w = external
    first = adopt(w)
    w.procs[w.pid] = replace(w.procs[w.pid], started="new-instance")
    w.endpoint = w.endpoint.replace("synthetic-guid", "new-guid")
    second = adopt(w)
    assert second.generation != first.generation
    with pytest.raises(bs.BrowserIdentityLost):
        bs.validate_generation(first, expected=bs.scope(w.cfg))
    owner(w)
    with pytest.raises(bs.BrowserIdentityLost, match="generation"):
        bs.ensure(w.cfg, existing_generation=first.generation)


def test_generation_includes_external_identity_fields(external):
    w = external
    binding = adopt(w)
    w.session.write_text(json.dumps({**binding.dump(), "endpoint": w.endpoint.replace("synthetic-guid", "foreign")}))
    with pytest.raises(bs.BrowserIdentityLost):
        bs.validate_generation(binding, expected=bs.scope(w.cfg))


def test_external_close_always_refused(external):
    w = external
    with pytest.raises(bs.BrowserIdentityLost):
        bs.close(adopt(w), expected=bs.scope(w.cfg), timeout=1)


def test_cli_explicit_adoption_only(external, monkeypatch, capsys):
    w = external
    monkeypatch.setattr(workspace, "resolve_settings", lambda **k: w.cfg)
    assert workspace.main(["chrome", "--adopt-existing", w.endpoint, "--pid", str(w.pid)]) == 0
    assert "Chrome" in capsys.readouterr().out
    assert json.loads(w.session.read_text())["external"] is True
    assert workspace.main(["chrome", "--pid", str(w.pid)]) == 2
    assert workspace.main(["chrome", "--adopt-existing", w.endpoint]) == 2


def test_corrupt_registration_is_never_replaced(external):
    w = external
    w.session.parent.mkdir()
    w.session.write_bytes(b"unrecognized record\n")
    with pytest.raises(bs.BrowserIdentityLost):
        adopt(w)
    assert w.session.read_bytes() == b"unrecognized record\n"
    assert not w.calls


@pytest.mark.parametrize(
    "fields",
    [
        {"external": "false"},
        {"external": 1},
        {"executable": ""},
        {"executable": None},
        {"executable": 123},
        {"executable": ["/chrome"]},
        {"pid": []},
        {"pid": True},
        {"started": ""},
        {"generation": []},
        {"endpoint": 123},
        {"profile": []},
    ],
)
def test_incomplete_external_identity_is_refused(external, fields):
    w = external
    binding = adopt(w)
    w.session.write_text(json.dumps({**binding.dump(), **fields}))
    saved = w.session.read_bytes()
    w.calls.clear()
    w.connections.clear()
    with pytest.raises(bs.BrowserIdentityLost):
        bs.inspect(w.cfg)
    assert w.session.read_bytes() == saved
    assert not w.connections
    assert not w.calls


def test_launch_defense_rejects_attach_only_even_after_session_loss(external):
    w = external
    with pytest.raises(bs.BrowserIdentityLost):
        bs._launch(w.cfg, bs.scope(w.cfg), w.session, {}, lambda: True)


def test_disabling_attach_only_cannot_take_over_live_external_browser(external):
    w = external
    adopt(w)
    w.raw["chrome_attach_only"] = False
    w.applicant.write_text(yaml.safe_dump(w.raw))
    owner(w)
    for operation in (bs.ensure, bs.open_instance, bs.inspect):
        with pytest.raises(bs.BrowserIdentityLost):
            operation(w.cfg)


def test_unreadable_os_argv_refuses_registration(external, monkeypatch):
    def denied(pid):
        raise PermissionError("synthetic denied OS arguments")

    monkeypatch.setattr(bs, "process_arguments", denied)
    with pytest.raises(bs.BrowserIdentityLost):
        adopt(external)
    assert not external.session.exists()
    assert not external.calls


def test_real_fixed_port_empty_profile_preserves_original_tabs(tmp_path):
    """Real headless Chromium, only about:blank; fixture owns and terminates its own process."""
    import socket
    import subprocess
    import time

    import httpx
    from playwright.sync_api import sync_playwright

    from intent_job_agent.store import Store

    root = tmp_path / "workspace"
    profile = tmp_path / "Synthetic Chrome Jobs"
    profile.mkdir()
    folder = root / "applicant"
    folder.mkdir(parents=True)
    (folder / "applicant.yaml").write_text(
        yaml.safe_dump(
            {
                "profile": "profile.json",
                "resumes": [{"id": "main", "pdf": "main.pdf", "text": "main.md"}],
                "careful_companies": [],
                "chrome_user_data_dir": str(profile),
                "chrome_attach_only": True,
            }
        )
    )
    cfg = settings()
    cfg = cfg.model_copy(
        update={"storage": cfg.storage.model_copy(update={"data_dir": str(root), "db_path": str(root / "coord.db")})}
    )
    Store(cfg.storage.db_path, cfg).db.close()
    with sync_playwright() as p:
        executable = p.chromium.executable_path
    cfg = cfg.model_copy(update={"apply": cfg.apply.model_copy(update={"browser_executable": executable})})
    with socket.socket() as reserved:
        reserved.bind(("127.0.0.1", 0))
        port = reserved.getsockname()[1]
    arguments = [
        arg.replace("--remote-debugging-port=0", f"--remote-debugging-port={port}")
        for arg in bs.launch_arguments(executable, profile, headless=True, own=True)
    ]
    proc = subprocess.Popen([*arguments, "about:blank"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        deadline = time.monotonic() + 10
        with httpx.Client(trust_env=False, timeout=0.5) as client:
            while True:
                try:
                    endpoint = client.get(f"http://127.0.0.1:{port}/json/version").json()["webSocketDebuggerUrl"]
                    break
                except httpx.HTTPError:
                    assert proc.poll() is None and time.monotonic() < deadline, "synthetic browser failed to start"
                    time.sleep(0.05)
        identity = watchdog.processes()[proc.pid]
        probe = bs.BrowserBinding(
            root=str(root),
            db_path=str(root / "coord.db"),
            profile=str(profile),
            generation="fixture",
            pid=proc.pid,
            started=identity.started,
            endpoint=endpoint,
            owner_pid=0,
            owner_started="",
            external=True,
            executable=str(Path(executable).resolve()),
        )
        before = [(target["id"], target["url"]) for target in bs.targets(probe, expected=bs.scope(cfg))]
        assert before and all(url == "about:blank" for _, url in before)
        assert not (profile / "DevToolsActivePort").exists()
        binding = bs.adopt_existing(cfg, endpoint=endpoint, pid=proc.pid)
        assert binding.pid == proc.pid
        assert bs.inspect(cfg) == binding
        assert bs.open_instance(cfg) == binding
        after = [(target["id"], target["url"]) for target in bs.targets(binding, expected=bs.scope(cfg))]
        assert after == before
        assert not (profile / "DevToolsActivePort").exists()
    finally:
        proc.terminate()
        proc.wait(timeout=5)
