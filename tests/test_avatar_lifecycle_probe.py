"""Deterministic lifecycle diagnostic admission, failure, and evidence fixtures."""

import ctypes
from ctypes import wintypes
import heapq
from pathlib import Path
from types import SimpleNamespace

import pytest

from amika import __main__ as launcher
from amika.avatar import crash_fixture, lifecycle_probe as probe
from scripts import probe_avatar_lifecycle as script


CLOSE_KEYS = ("window_closed", "sdk_owner_released", "snapshot_pins_released")


class Signal:
    def __init__(self):
        self.callbacks = []

    def connect(self, callback):
        self.callbacks.append(callback)

    def emit(self, *args):
        for callback in tuple(self.callbacks):
            callback(*args)


@pytest.fixture
def run_lifecycle(tmp_path, monkeypatch):
    """Emulate Qt's ignored pre-exec quit without creating windows or workers."""
    monkeypatch.setattr(crash_fixture, "_repository", lambda: tmp_path)

    def run(*, failure=None, shutdown=True, cleanup_error=None, missing_proof=None,
            changed_geometry=False, context_rejected=False, cycles=1, timeout_ms=1000):
        events, callbacks, sessions = [], [], []
        clock = {"now": 0, "sequence": 0, "running": False, "quit": False}

        def schedule(duration, callback):
            clock["sequence"] += 1
            heapq.heappush(callbacks, (clock["now"] + duration, clock["sequence"], callback))

        class App:
            @staticmethod
            def instance():
                return None

            def __init__(self, argv):
                pass

            def setQuitOnLastWindowClosed(self, enabled):
                assert enabled is False

            def exec(self):
                events.append("exec")
                clock.update(running=True, quit=False)
                for _ in range(100):
                    if clock["quit"]:
                        clock["running"] = False
                        return 0
                    assert callbacks, "Qt loop remained alive without a pending quit"
                    clock["now"], _, callback = heapq.heappop(callbacks)
                    callback()
                raise AssertionError("Qt loop remained alive after bounded diagnostic work")

            def quit(self):
                events.append("quit")
                # QApplication.quit before exec has no effect on the next event loop.
                if clock["running"]:
                    clock["quit"] = True

        class Timer:
            def __init__(self):
                self.timeout = Signal()
                self.active = False

            def setInterval(self, interval):
                self.interval = interval

            def start(self):
                self.active = True
                schedule(self.interval, self.fire)

            def fire(self):
                if self.active:
                    self.timeout.emit()
                    if self.active:
                        schedule(self.interval, self.fire)

            def stop(self):
                self.active = False
                events.append("timer-stop")

        class Window:
            def __init__(self, session, reason):
                self.session = session
                self.reason = reason
                self.process = SimpleNamespace(stopped=False)
                self.shutdown_flags = {}
                self.geometry = [-720, 144, 420, 620]
                if changed_geometry and reason == "context":
                    self.geometry[0] += 10

            def isVisible(self):
                return not self.process.stopped

            def report(self):
                return {"frames": 20, "geometry": self.geometry.copy(),
                        "isolated_renderer": True, "error_type": None,
                        "resource_cleanup_error_type": None,
                        "alpha_samples": {"zero": 10, "opaque": 5, "partial": 3},
                        "prepared_body_parameter_count": 3}

            def stop(self):
                self.process.stopped = True
                self.shutdown_flags = dict.fromkeys(CLOSE_KEYS, True)
                self.shutdown_flags["cleanup_error_type"] = None
                if missing_proof and self.reason == missing_proof[0]:
                    self.shutdown_flags.pop(missing_proof[1])

            def probe_context_loss(self):
                events.append("context-loss")
                if context_rejected:
                    return False
                self.stop()
                schedule(1, lambda: self.session.activate("context"))
                return True

        class Session:
            def __init__(self, cache):
                self.ready, self.failed = Signal(), Signal()
                self.generation = 0
                self.window = None
                self.is_suspended = False
                self._retired = []
                self.native_cleanup_errors = []
                self.closed = False
                self.loads = 0
                self.recovered = self.resumed = 0
                sessions.append(self)

            def activate(self, reason):
                self.generation += 1
                self.window = Window(self, reason)
                if reason == "context":
                    self.recovered += 1
                elif reason == "resume":
                    self.resumed += 1
                self.ready.emit(self.generation)

            def load(self, selected):
                self.loads += 1
                events.append("load")
                if self.loads == 1 and failure == "synchronous":
                    self.failed.emit(self.generation, "preparation_failed")
                elif self.loads == 1 and failure == "asynchronous":
                    schedule(1, lambda: self.failed.emit(self.generation, "native_preflight_failed"))
                elif self.loads == 1 and failure == "timeout":
                    pass
                elif self.loads == 1 and failure == "exception":
                    raise RuntimeError("private fixture path must not enter reports")
                else:
                    schedule(1, lambda: self.activate("baseline"))

            def suspend(self):
                events.append("suspend")
                self.is_suspended = True
                self.generation += 1
                self.window.stop()
                self.window = None

            def resume(self):
                events.append("resume")
                self.is_suspended = False
                schedule(1, lambda: self.activate("resume"))

            def close(self):
                if not self.closed:
                    events.append("session-close")
                    self.closed = True
                    if self.window is not None:
                        self.window.stop()
                        self.window = None

            def shutdown(self, timeout):
                events.append(("shutdown", timeout))
                self.close()
                if cleanup_error:
                    self.native_cleanup_errors.append(cleanup_error)
                return shutdown

            def lifecycle_report(self):
                return {"automatic_recovery_succeeded": self.recovered,
                        "resume_rebuilds": self.resumed}

        class Power:
            def __init__(self, app):
                self.suspended, self.resumed = Signal(), Signal()
                self._filter = SimpleNamespace(nativeEventFilter=self.broadcast)

            def broadcast(self, event_type, address):
                message = wintypes.MSG.from_buffer_copy(
                    ctypes.string_at(address, ctypes.sizeof(wintypes.MSG)))
                assert message.message == probe.WM_POWERBROADCAST
                signal = self.suspended if message.wParam == probe.PBT_APMSUSPEND else self.resumed
                schedule(0, signal.emit)
                return False, 0

            def close(self):
                events.append("power-close")

        monkeypatch.setattr(probe, "QApplication", App)
        monkeypatch.setattr(probe, "QTimer", Timer)
        monkeypatch.setattr(probe, "AvatarSession", Session)
        monkeypatch.setattr(probe, "PowerEvents", Power)
        monkeypatch.setattr(probe.time, "monotonic", lambda: clock["now"] / 1000)
        monkeypatch.setattr(probe, "ensure_process_lifetime", lambda: events.append("ownership"))
        report = probe.avatar_lifecycle_probe(tmp_path / "selected.model3.json",
            tmp_path / ".local/data", cycles=cycles, timeout_ms=timeout_ms)
        return report, events, sessions[0], clock["now"]

    return run


def test_synchronous_load_failure_never_enters_event_loop_and_still_shuts_down(run_lifecycle):
    report, events, _, _ = run_lifecycle(failure="synchronous")
    assert "exec" not in events
    assert report["error_code"] == "preparation_failed"
    assert report["owned_workers_stopped"]
    assert not report["context_recovery_verified"]
    assert not report["power_notification_recovery_verified"]
    assert events[-3:] == ["timer-stop", "power-close", ("shutdown", 8.0)]


def test_preparation_exception_closes_session_without_disclosing_exception_text(run_lifecycle):
    report, events, session, _ = run_lifecycle(failure="exception")
    assert "exec" not in events and session.closed
    assert report["error_code"] == "lifecycle_probe_failed"
    assert "private fixture path" not in str(report)
    assert report["owned_workers_stopped"]
    assert events[-3:] == ["timer-stop", "power-close", ("shutdown", 8.0)]


@pytest.mark.parametrize("failure,code", [
    ("asynchronous", "native_preflight_failed"), ("timeout", "lifecycle_timeout"),
])
def test_failure_or_readiness_timeout_unregisters_power_and_stops_workers(run_lifecycle, failure, code):
    report, events, session, elapsed = run_lifecycle(failure=failure)
    assert report["error_code"] == code and report["cycles"] == []
    assert session.closed and report["owned_workers_stopped"]
    assert not report["context_recovery_verified"]
    assert not report["power_notification_recovery_verified"]
    assert elapsed <= 1000
    assert events[-3:] == ["timer-stop", "power-close", ("shutdown", 8.0)]


def test_complete_cycles_require_distinct_generations_and_keep_physical_gates_false(run_lifecycle):
    report, events, _, _ = run_lifecycle(cycles=2)
    assert report["context_recovery_verified"] and report["power_notification_recovery_verified"]
    assert report["owned_workers_stopped"] and report["native_cleanup_errors"] == []
    assert len(report["cycles"]) == 2 and events.count("load") == 2
    for cycle in report["cycles"]:
        assert (cycle["baseline"]["generation"] < cycle["context_recovered"]["generation"]
                < cycle["power_resumed"]["generation"])
        assert cycle["baseline"]["geometry"] == cycle["context_recovered"]["geometry"]
        assert cycle["baseline"]["geometry"] == cycle["power_resumed"]["geometry"]
        assert all(cycle[name][key] for name in ("context_shutdown", "suspend_shutdown")
                   for key in CLOSE_KEYS)
    assert report["physical_suspend_resume_verified"] is False
    assert report["driver_reset_verified"] is False
    assert report["migration_complete"] is False


@pytest.mark.parametrize("options", [
    {"shutdown": False}, {"cleanup_error": "SnapshotCleanupError"},
    {"missing_proof": ("baseline", "sdk_owner_released")},
    {"missing_proof": ("context", "snapshot_pins_released")},
])
def test_rendered_cycles_cannot_override_missing_cleanup_evidence(run_lifecycle, options):
    report, _, _, _ = run_lifecycle(**options)
    assert report["cycles"][0]["power_resumed"]["frames"] == 20
    assert not report["context_recovery_verified"]
    assert not report["power_notification_recovery_verified"]
    if options.get("cleanup_error"):
        assert report["native_cleanup_errors"] == [options["cleanup_error"]]


@pytest.mark.parametrize("options,code", [
    ({"changed_geometry": True}, "geometry_changed"),
    ({"context_rejected": True}, "context_probe_rejected"),
])
def test_failed_context_exercise_cannot_claim_recovery(run_lifecycle, options, code):
    report, _, session, _ = run_lifecycle(**options)
    assert report["error_code"] == code and session.closed
    assert not report["context_recovery_verified"]
    assert not report["power_notification_recovery_verified"]


@pytest.mark.parametrize("options", [
    {"cycles": True}, {"cycles": 0}, {"cycles": 5}, {"cycles": 1.0},
    {"timeout_ms": True}, {"timeout_ms": 999}, {"timeout_ms": 300001},
])
def test_invalid_budgets_are_rejected_before_ownership_or_qt(monkeypatch, tmp_path, options):
    def unexpected():
        pytest.fail("Invalid diagnostics reached process ownership")
    monkeypatch.setattr(probe, "ensure_process_lifetime", unexpected)
    with pytest.raises(ValueError):
        probe.avatar_lifecycle_probe(tmp_path / "model.json", tmp_path / ".local/data", **options)


@pytest.mark.parametrize("name", ["outside", "traversal", "redirected"])
def test_data_path_admission_precedes_any_owned_work(monkeypatch, tmp_path, name):
    monkeypatch.setattr(crash_fixture, "_repository", lambda: tmp_path)
    path = tmp_path / ("elsewhere" if name == "outside" else ".local/data")
    if name == "traversal":
        path = tmp_path / ".local/subdir/../data"
    if name == "redirected":
        original = Path.resolve
        monkeypatch.setattr(Path, "resolve", lambda self, *args, **kwargs:
            tmp_path / "elsewhere" if self == path else original(self, *args, **kwargs))
    monkeypatch.setattr(probe, "ensure_process_lifetime", lambda: pytest.fail("Path reached ownership"))
    with pytest.raises(ValueError, match="repository's .local"):
        probe.avatar_lifecycle_probe(tmp_path / "model.json", path)


@pytest.mark.parametrize("arguments", [[], ["--avatar", "explicit.model3.json"],
                                     ["--data-dir", ".local/diagnostics"]])
def test_launcher_requires_explicit_model_and_data_before_probe(monkeypatch, arguments):
    monkeypatch.setattr(probe, "avatar_lifecycle_probe", lambda *a, **k:
                        pytest.fail("Incomplete selection reached native work"))
    with pytest.raises(SystemExit) as error:
        launcher.main(["--avatar-lifecycle-probe", *arguments])
    assert error.value.code == 2


@pytest.mark.parametrize("module,arguments", [
    (launcher, ["--avatar-lifecycle-probe", "--avatar", "explicit.model3.json"]),
    (script, ["--model", "explicit.model3.json"]),
])
def test_report_outside_repository_is_rejected_before_native_work(monkeypatch, module, arguments):
    outside = Path(__file__).resolve().parents[2] / "my waipu/must-not-write.json"
    calls = []
    def fake_probe(*args, **kwargs):
        calls.append("probe")
        return {"context_recovery_verified": False, "power_notification_recovery_verified": False}
    monkeypatch.setattr(probe, "avatar_lifecycle_probe", fake_probe)
    monkeypatch.setattr(script, "avatar_lifecycle_probe", fake_probe)
    # A regression must remain read-only even if admission fails under test.
    monkeypatch.setattr(Path, "mkdir", lambda *a, **k: calls.append("mkdir"))
    monkeypatch.setattr(Path, "write_text", lambda *a, **k: calls.append("write"))
    with pytest.raises(SystemExit) as error:
        module.main([*arguments, "--data-dir", ".local/diagnostics", "--report", str(outside)])
    assert error.value.code == 2
    assert calls == []


@pytest.mark.parametrize("name", ["traversal", "redirected"])
def test_launcher_report_cannot_follow_traversal_or_redirected_paths(monkeypatch, tmp_path, name):
    monkeypatch.setattr(crash_fixture, "_repository", lambda: tmp_path)
    output = tmp_path / ".local/subdir/../report.json" if name == "traversal" else (
        tmp_path / ".local/redirected/report.json")
    if name == "redirected":
        original = Path.resolve
        monkeypatch.setattr(Path, "resolve", lambda self, *args, **kwargs:
            tmp_path / ".local/unselected/report.json" if self == output else (
                original(self, *args, **kwargs)))
    monkeypatch.setattr(probe, "avatar_lifecycle_probe", lambda *a, **k:
                        pytest.fail("Unadmitted report path reached native work"))
    with pytest.raises(SystemExit) as error:
        launcher.main(["--avatar-lifecycle-probe", "--avatar", "selected.model3.json",
                       "--data-dir", str(tmp_path / ".local/data"), "--report", str(output)])
    assert error.value.code == 2


def test_launcher_report_storage_failure_returns_failure_after_probe(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(crash_fixture, "_repository", lambda: tmp_path)
    calls = []
    def completed_probe(*args, **kwargs):
        calls.append("completed")
        return {"context_recovery_verified": True, "power_notification_recovery_verified": True}
    def storage_failure(*args, **kwargs):
        raise PermissionError("private storage details")
    monkeypatch.setattr(probe, "avatar_lifecycle_probe", completed_probe)
    monkeypatch.setattr(Path, "write_text", storage_failure)
    status = launcher.main(["--avatar-lifecycle-probe", "--avatar", "selected.model3.json",
        "--data-dir", str(tmp_path / ".local/data"), "--report", str(tmp_path / ".local/report.json")])
    assert status == 1 and calls == ["completed"]
    assert capsys.readouterr().out.strip() == '{"code": "REPORT_STORAGE"}'
