"""Diagnostic staging fixtures; no SDK, GPU, microphone, or provider activity."""

from copy import deepcopy
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from amika.avatar import crash_fixture as fixture
from amika.avatar.recovery import OwnerIdentity


OWNER = OwnerIdentity(200, 2000)
CHILD = OwnerIdentity(300, 3000)
NONCE = "a" * 32
NAME = "amika-avatar-" + "b" * 32
STATUS = SimpleNamespace(owner_pid=OWNER.pid, owner_created_100ns=OWNER.created,
                         protected=True, handle_inheritable=False)


@pytest.fixture
def isolated(monkeypatch, tmp_path):
    monkeypatch.setattr(fixture, "REPOSITORY", tmp_path)
    monkeypatch.setattr(fixture, "ensure_process_lifetime", lambda: STATUS)
    monkeypatch.setattr(fixture, "process_identity", lambda pid=None: CHILD)
    return tmp_path / "run"


@pytest.mark.parametrize("stage,model", [("foreign", None), ("renderer", None),
                                          ("partial", Path("model.model3.json"))])
def test_invalid_arguments_do_not_create_files(isolated, stage, model):
    assert fixture.run_parent_crash_fixture(stage, isolated, isolated / "ready.json", model) == 2
    assert not isolated.exists()


def test_reference_and_external_report_paths_are_rejected(isolated):
    external = isolated.parent / "external"
    with pytest.raises(fixture.FixtureError, match="invalid_fixture_paths"):
        fixture._paths("bootstrap", external / ".." / "external", external / "ready.json", None)
    with pytest.raises(fixture.FixtureError, match="invalid_fixture_paths"):
        fixture._paths("bootstrap", isolated, external / "ready.json", None)
    assert not external.exists()


def test_frozen_fixture_uses_executable_repository_and_contains_output(monkeypatch, tmp_path):
    executable = tmp_path / "dist/Amika/Amika.exe"
    executable.parent.mkdir(parents=True)
    executable.write_bytes(b"diagnostic layout fixture")
    monkeypatch.setattr(fixture.sys, "frozen", True, raising=False)
    monkeypatch.setattr(fixture.sys, "executable", str(executable))
    monkeypatch.setattr(fixture, "REPOSITORY", executable.parent / "_internal")
    data = tmp_path / ".local/crash-audit"
    assert fixture._repository() == tmp_path
    assert fixture._paths("bootstrap", data, data / "ready.json", None) == (
        data, data / "ready.json")
    outside = tmp_path.parent / "other-repository"
    with pytest.raises(fixture.FixtureError, match="invalid_fixture_paths"):
        fixture._paths("bootstrap", outside, outside / "ready.json", None)
    with pytest.raises(fixture.FixtureError, match="invalid_fixture_paths"):
        fixture._paths("bootstrap", data, outside / "ready.json", None)
    assert not outside.exists()


@pytest.mark.parametrize("layout", ["Amika.exe", "release/Amika/Amika.exe",
                                    "dist/Other/Amika.exe", "dist/Amika/Other.exe"])
def test_frozen_fixture_rejects_installed_or_unexpected_bundle_layout(monkeypatch, tmp_path, layout):
    executable = tmp_path / layout
    executable.parent.mkdir(parents=True, exist_ok=True)
    executable.write_bytes(b"unexpected bundle")
    monkeypatch.setattr(fixture.sys, "frozen", True, raising=False)
    monkeypatch.setattr(fixture.sys, "executable", str(executable))
    data = tmp_path / ".local/crash-audit"
    assert fixture.run_parent_crash_fixture("bootstrap", data, data / "ready.json") == 2
    assert not data.exists()


def test_atomic_reports_replace_starting_without_leaving_temporaries(isolated):
    isolated.mkdir()
    path = isolated / "ready.json"
    first = fixture._report("bootstrap", OWNER, STATUS, NONCE, "starting")
    fixture._write_marker(path, first)
    fixture._write_marker(path, fixture._report("bootstrap", OWNER, STATUS, NONCE, "ready",
                                               children=(CHILD,)))
    document = fixture._read_marker(path)
    assert document["phase"] == "ready"
    assert document["parent"] == {"pid": 200, "created_100ns": 2000}
    assert document["children"] == [{"pid": 300, "created_100ns": 3000}]
    assert document["job"] == {"protected": True, "handle_inheritable": False}
    assert document["migration_complete"] is False and document["physical_aec_passed"] is False
    assert set(isolated.iterdir()) == {path}


@pytest.mark.skipif(fixture.os.name != "nt", reason="Requires Windows sharing modes")
def test_exclusive_writer_hides_incomplete_json_from_both_readers(monkeypatch, tmp_path):
    from amika.avatar import recovery
    from scripts import probe_parent_crash

    path = tmp_path / "report.json"
    path.write_text('{"phase":"starting","old_field":true}')
    native, observations = recovery._api(), []

    class API:
        def __getattr__(self, name):
            return getattr(native, name)

        def WriteFile(self, *args):
            result = native.WriteFile(*args)
            observations.append((fixture._read_marker(path), probe_parent_crash._read_json(path)))
            return result

    monkeypatch.setattr(recovery, "_api", lambda: API())
    fixture._exclusive_write(path, b'{"phase":"ready"}')
    assert observations == [(None, None)]
    assert fixture._read_marker(path) == {"phase": "ready"}


@pytest.mark.parametrize("contents", [b"[]", b'{"nonce":"a","nonce":"b"}',
                                      b'{"size":NaN}', b"\xff",
                                      b"x" * (fixture.MAX_MARKER_BYTES + 1)])
def test_ambiguous_or_oversized_markers_are_rejected(tmp_path, contents):
    marker = tmp_path / "marker.json"
    marker.write_bytes(contents)
    with pytest.raises(fixture.FixtureError, match="invalid_fixture_marker"):
        fixture._read_marker(marker)


def test_crash_trigger_requires_exact_nonce_and_action(tmp_path):
    marker = tmp_path / "crash.now"
    assert fixture._crash_requested(marker, NONCE) is False
    marker.write_text(json.dumps({"nonce": "c" * 32, "action": "exit"}))
    assert fixture._crash_requested(marker, NONCE) is False
    marker.write_text(json.dumps({"nonce": NONCE, "action": "exit"}))
    assert fixture._crash_requested(marker, NONCE) is True
    marker.write_text(json.dumps({"nonce": NONCE, "action": "exit", "extra": 1}))
    with pytest.raises(fixture.FixtureError, match="invalid_crash_trigger"):
        fixture._crash_requested(marker, NONCE)


@pytest.mark.parametrize("identity", [{"pid": True, "created_100ns": 3000},
                                      {"pid": OWNER.pid, "created_100ns": 3000},
                                      {"pid": CHILD.pid, "created_100ns": 1}])
def test_child_identity_rejects_parent_reuse_and_invalid_timestamps(isolated, identity):
    with pytest.raises(fixture.FixtureError, match="invalid_child_identity"):
        fixture._child_identity(identity, OWNER)


def test_child_identity_compares_real_creation_stamp(isolated):
    with pytest.raises(fixture.FixtureError, match="child_identity_changed"):
        fixture._child_identity({"pid": CHILD.pid, "created_100ns": CHILD.created + 1}, OWNER)


class Held(BaseException):
    pass


def test_bootstrap_child_publishes_before_any_request_read(monkeypatch, tmp_path):
    marker, events = tmp_path / "child-ready.json", []
    channel = SimpleNamespace(close=lambda: events.append("closed"))
    monkeypatch.setattr(fixture, "process_identity", lambda: CHILD)

    def hold():
        value = fixture._read_marker(marker)
        assert value["before_request_read"] is True
        assert value["child"] == {"pid": CHILD.pid, "created_100ns": CHILD.created}
        events.append("held")
        raise Held()

    monkeypatch.setattr(fixture, "_hold", hold)
    with pytest.raises(Held):
        fixture._bootstrap_worker(channel, "validate", marker=str(marker), nonce=NONCE)
    assert events == ["held", "closed"]


def test_partial_child_stalls_inside_real_copy_after_empty_output_claim(monkeypatch, tmp_path):
    from amika.avatar import file_worker, snapshot

    source = tmp_path / "source.moc3"
    source.write_bytes(b"MOC3" + b"x" * (snapshot.CHUNK_BYTES * 2))
    directory = tmp_path / NAME
    directory.mkdir()
    target, marker = directory / "asset-0000.moc3", tmp_path / "child-ready.json"
    claimed = []
    original_copy, original_pin = snapshot._copy_asset, snapshot._read_pin
    monkeypatch.setattr(fixture, "process_identity", lambda: CHILD)

    def claim(output):
        assert output.tell() == 0 and target.stat().st_size == 0
        claimed.append("before_write")

    def dispatch(channel, operation):
        assert operation == "snapshot"
        snapshot._copy_asset(source, target, claim=claim)

    monkeypatch.setattr(file_worker, "_run_file_task", dispatch)
    monkeypatch.setattr(fixture, "_hold", lambda: (_ for _ in ()).throw(Held()))
    with pytest.raises(Held):
        fixture._partial_worker(None, "snapshot", marker=str(marker), nonce=NONCE)
    value = fixture._read_marker(marker)
    assert claimed == ["before_write"]
    assert 0 < value["copied_bytes"] < source.stat().st_size
    assert value["manifest_present"] is False and value["claimed_before_write"] is True
    assert value["snapshot"] == NAME
    assert snapshot._copy_asset is original_copy and snapshot._read_pin is original_pin


def test_partial_fixture_uses_owned_task_and_requires_journal(isolated, monkeypatch):
    requests = []
    monkeypatch.setattr(fixture, "AvatarFileTask", lambda *a, **kw: requests.append((a, kw)))
    isolated.mkdir()
    diagnostic = fixture._FileFixture("partial", isolated, OWNER, NONCE)
    diagnostic.start()
    args, options = requests[0]
    assert args[0] == "snapshot"
    descriptor, parameters, cache, directory = args[1]
    assert parameters == () and cache == isolated / "cache/avatar-prepared"
    assert directory.parent == cache and descriptor.path.parent == isolated / "fixture-source"
    assert diagnostic.lease.journal_required is True
    assert options["timeout"] == 120
    assert options["worker_target"].func is fixture._partial_worker


def test_partial_readiness_requires_actual_claimed_bytes(isolated):
    isolated.mkdir()
    diagnostic = fixture._FileFixture("partial", isolated, OWNER, NONCE,
        task=SimpleNamespace(poll=lambda: False),
        lease=SimpleNamespace(_directory=isolated / NAME))
    value = {"nonce": NONCE, "stage": "partial", "child": fixture._identity(CHILD),
             "snapshot": NAME, "copied_bytes": 100, "manifest_present": False,
             "claimed_before_write": True}
    fixture._write_marker(isolated / "child-ready.json", value)
    assert diagnostic.readiness()[2]["copied_bytes"] == 100
    value["claimed_before_write"] = False
    fixture._write_marker(isolated / "child-ready.json", value)
    with pytest.raises(fixture.FixtureError, match="partial_staging_unverified"):
        diagnostic.readiness()


def test_fixture_preserves_inputs_if_worker_does_not_stop(isolated):
    isolated.mkdir()
    source = isolated / "source.moc3"
    source.write_bytes(b"keep")
    diagnostic = fixture._FileFixture("partial", isolated, OWNER, NONCE,
        task=SimpleNamespace(close=lambda **kw: False), inputs={source: "unused"})
    assert diagnostic.close() is False
    assert source.read_bytes() == b"keep"


def renderer_snapshot(cache):
    value = {"frames": 12, "isolated_renderer": True, "renderer_visible": True,
             "error_type": None, "resource_cleanup_error_type": None}
    lease = SimpleNamespace(_cache_root=cache, _directory=cache / NAME, journal_required=True)
    process = SimpleNamespace(pid=CHILD.pid, is_alive=lambda: True)
    return value, True, lease, process


def test_renderer_readiness_uses_only_copied_scalars_and_live_process(isolated):
    cache = isolated / "cache/avatar-prepared"
    value = fixture._renderer_readiness(renderer_snapshot(cache), OWNER, cache)
    assert value[0] == (CHILD,)
    assert value[1] == NAME
    assert value[2] == {"frames": 12, "activated": True, "visible": True,
                        "isolated_renderer": True}
    assert fixture._renderer_readiness(None, OWNER, cache) is None


@pytest.mark.parametrize("field,value", [("frames", 0), ("frames", True),
                                         ("renderer_visible", False),
                                         ("isolated_renderer", False),
                                         ("error_type", "native_crash")])
def test_renderer_readiness_rejects_hidden_or_failed_frames(isolated, field, value):
    cache = isolated / "cache/avatar-prepared"
    state = renderer_snapshot(cache)
    state[0][field] = value
    with pytest.raises(fixture.FixtureError, match="renderer_activation_unverified"):
        fixture._renderer_readiness(state, OWNER, cache)


def test_renderer_readiness_rejects_dead_child_and_legacy_snapshot(isolated):
    cache = isolated / "cache/avatar-prepared"
    state = renderer_snapshot(cache)
    state[2].journal_required = False
    with pytest.raises(fixture.FixtureError, match="renderer_snapshot_unverified"):
        fixture._renderer_readiness(state, OWNER, cache)
    state[2].journal_required = True
    state[3].is_alive = lambda: False
    with pytest.raises(fixture.FixtureError, match="renderer_child_failed"):
        fixture._renderer_readiness(state, OWNER, cache)


class AbruptExit(BaseException):
    pass


def test_starting_precedes_spawn_and_ready_precedes_abrupt_exit(isolated, monkeypatch):
    events, reports = [], []
    original_write = fixture._write_marker

    def write(path, value):
        events.append(value["phase"])
        reports.append(deepcopy(value))
        original_write(path, value)

    class Diagnostic:
        def __init__(self, *args):
            pass

        def start(self):
            assert fixture._read_marker(isolated / "ready.json")["phase"] == "starting"
            events.append("spawn")

        def readiness(self):
            return (CHILD,), None, {"before_request_read": True}

        def close(self):
            events.append("mock_cleanup")
            return True

    def abrupt(code):
        assert code == 73
        events.append("exit")
        raise AbruptExit()

    monkeypatch.setattr(fixture, "_write_marker", write)
    monkeypatch.setattr(fixture, "_FileFixture", Diagnostic)
    monkeypatch.setattr(fixture, "_crash_requested", lambda *a: True)
    monkeypatch.setattr(fixture.os, "_exit", abrupt)
    with pytest.raises(AbruptExit):
        fixture.run_parent_crash_fixture("bootstrap", isolated, isolated / "ready.json")
    assert events == ["starting", "spawn", "ready", "exit", "mock_cleanup"]
    assert [report["phase"] for report in reports] == ["starting", "ready"]


def test_failed_startup_reports_bounded_error_after_cleanup(isolated, monkeypatch):
    class Diagnostic:
        def __init__(self, *args):
            pass

        def start(self):
            raise OSError("C:/private/reference/path or credential")

        def close(self):
            return True

    monkeypatch.setattr(fixture, "_FileFixture", Diagnostic)
    report = isolated / "ready.json"
    assert fixture.run_parent_crash_fixture("bootstrap", isolated, report) == 1
    value = fixture._read_marker(report)
    assert value["phase"] == "failed" and value["error_code"] == "fixture_failed"
    assert value["owned_worker_stopped"] is True
    assert "private" not in report.read_text() and "credential" not in report.read_text()


def test_readiness_timeout_never_claims_abrupt_crash(isolated, monkeypatch):
    isolated.mkdir()
    times = iter([0, 0, fixture.READY_SECONDS])
    monkeypatch.setattr(fixture.time, "monotonic", lambda: next(times))
    monkeypatch.setattr(fixture.time, "sleep", lambda _: None)
    monkeypatch.setattr(fixture.os, "_exit", lambda *a: pytest.fail("must not exit"))
    with pytest.raises(fixture.FixtureError, match="fixture_readiness_timeout"):
        fixture._monitor("bootstrap", isolated, isolated / "ready.json", OWNER, STATUS,
                         NONCE, lambda: None)


def test_renderer_monitor_failure_quits_before_touching_failed_state(monkeypatch, tmp_path):
    from PySide6 import QtCore, QtWidgets
    from amika.ui import avatar_loader

    events, timers = [], []

    class Signal:
        def connect(self, callback):
            self.callback = callback

        def emit(self, *args):
            self.callback(*args)

    class Timer:
        def __init__(self):
            self.timeout = Signal()
            timers.append(self)

        def setInterval(self, interval):
            assert interval == 20

        def start(self):
            pass

        def stop(self):
            events.append("timer_stopped")

    class App:
        @staticmethod
        def instance():
            return None

        def __init__(self, *args):
            pass

        def setQuitOnLastWindowClosed(self, value):
            assert value is False

        def exec(self):
            timers[0].timeout.emit()

        def quit(self):
            events.append("quit")

    class Window:
        def report(self):
            events.append("unexpected_renderer_read")
            raise AssertionError("Failed monitor must take priority")

    class Session:
        def __init__(self, cache):
            self.ready, self.failed = Signal(), Signal()
            self.window = Window()

        def load(self, model):
            self.ready.emit(1)

        def shutdown(self, timeout):
            assert timeout == 6
            events.append("session_shutdown")
            return True

    class Thread:
        def __init__(self, *, target, name, daemon):
            self.target = target

        def start(self):
            self.target()

        def join(self, timeout):
            assert timeout == 2
            events.append("monitor_joined")

        def is_alive(self):
            return False

    def monitor(*args):
        raise fixture.FixtureError("fixture_report_busy")

    monkeypatch.setattr(QtCore, "QTimer", Timer)
    monkeypatch.setattr(QtWidgets, "QApplication", App)
    monkeypatch.setattr(avatar_loader, "AvatarSession", Session)
    monkeypatch.setattr(fixture.threading, "Thread", Thread)
    monkeypatch.setattr(fixture, "_monitor", monitor)
    result = fixture._run_renderer(tmp_path, tmp_path / "report.json", Path("unused.model3.json"),
                                   OWNER, STATUS, NONCE)
    assert result == ("fixture_report_busy", True)
    assert events == ["quit", "timer_stopped", "monitor_joined", "session_shutdown", "quit"]
