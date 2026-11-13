"""Deterministic desktop diagnostic ownership, observation, and gate fixtures."""

import heapq
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from amika.avatar import crash_fixture, desktop_probe as probe
from amika.desktop.display import ScreenSnapshot, inventory_report


CLOSE_KEYS = ("window_closed", "sdk_owner_released", "snapshot_pins_released")
PHYSICAL_FLAGS = ("physical_suspend_resume_verified", "driver_reset_verified",
                  "physical_aec_passed", "multi_monitor_dpi_verified",
                  "all_capture_backends_verified", "system_sleep_initiated",
                  "driver_reset_initiated", "microphone_capture_started", "desktop_pixels_saved",
                  "migration_complete")


class Signal:
    def __init__(self):
        self.callbacks = []

    def connect(self, callback):
        self.callbacks.append(callback)

    def emit(self, *args):
        for callback in tuple(self.callbacks):
            callback(*args)


@pytest.fixture
def run_display(tmp_path, monkeypatch):
    """Run synthetic Qt scheduling; no Qt object, capture, model, or process opens."""
    monkeypatch.setattr(crash_fixture, "_repository", lambda: tmp_path)

    def run(*, failure=None, monitors=1, monitor_indices=None, observe_seconds=0,
            timeout_ms=1000, response="valid", framebuffer=True, restored=True,
            exclusion=True, ratio_offset=0, evidence_error=None, shutdown=True,
            cleanup_error=None, scenario=None, missing_proof=None, resume_geometry_change=False):
        events, callbacks, sessions, powers, watchers = [], [], [], [], []
        clock = {"now": 0, "sequence": 0, "running": False, "quit": False}
        run.events, run.sessions, run.powers, run.watchers = events, sessions, powers, watchers

        def schedule(duration, callback):
            clock["sequence"] += 1
            heapq.heappush(callbacks, (clock["now"] + duration, clock["sequence"], callback))

        class App:
            @staticmethod
            def instance():
                return None

            def __init__(self, argv):
                events.append("app-created")

            def setQuitOnLastWindowClosed(self, enabled):
                assert enabled is False

            def exec(self):
                events.append("exec")
                clock.update(running=True, quit=False)
                for _ in range(1000):
                    if clock["quit"]:
                        clock["running"] = False
                        return 0
                    assert callbacks, "The Qt observer has no bounded pending work"
                    clock["now"], _, callback = heapq.heappop(callbacks)
                    callback()
                raise AssertionError("The desktop observer failed to reach bounded shutdown")

            def quit(self):
                events.append("quit")
                # Pre-exec quit must not conceal the original synchronous hang.
                if clock["running"]:
                    clock["quit"] = True

        class Timer:
            def __init__(self):
                self.timeout = Signal()
                self.active = False

            def setInterval(self, value):
                self.interval = value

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

        class Screens:
            def __init__(self, app):
                self.changed, self.failed = Signal(), Signal()
                self.closed = False
                self.snapshots = tuple(ScreenSnapshot(index, (index * 1600 - 1600, 0, 1600, 900),
                    (index * 1600 - 1600, 0, 1600, 900), 1 + index * 0.5,
                    (96.0, 96.0), (96.0, 96.0)) for index in range(monitors))
                watchers.append(self)

            def report(self):
                return inventory_report(self.snapshots, observed=False)

            def close(self):
                self.closed = True
                events.append("screens-close")

        class Power:
            def __init__(self, app):
                self.suspended, self.resumed = Signal(), Signal()
                self.closed = False
                powers.append(self)

            def close(self):
                self.closed = True
                events.append("power-close")

        class Window:
            def __init__(self, session, *, resumed=False):
                self.session = session
                self.display_checked = Signal()
                self.process = SimpleNamespace(stopped=False)
                self.shutdown_flags = {}
                self.resource_cleanup_error = None
                self.geometry = [-720, 144, 420, 620]
                if resumed and resume_geometry_change:
                    self.geometry[0] += 10
                self.request_number = 0

            def isVisible(self):
                return not self.process.stopped

            def report(self):
                return {"frames": 11 if failure == "not_rendered" else 20,
                        "geometry": self.geometry.copy()}

            def stop(self):
                self.process.stopped = True
                self.shutdown_flags = dict.fromkeys(CLOSE_KEYS, True)
                self.shutdown_flags["cleanup_error_type"] = None
                if missing_proof:
                    self.shutdown_flags.pop(missing_proof)

            def probe_display(self, geometry):
                self.request_number += 1
                identity = f"display-{self.request_number}"
                events.append(("display-request", tuple(geometry), identity))
                if response == "rejected":
                    return None
                target = next(item for item in watchers[0].snapshots if
                              item.geometry[0] <= geometry[0] < item.geometry[0] + item.geometry[2])
                evidence = {"device_pixel_ratio": target.device_pixel_ratio + ratio_offset,
                    "error_code": evidence_error, "geometry_restored": restored,
                    "framebuffer": {"dimensions_match": framebuffer},
                    "background": {"total_pixels": geometry[2] * geometry[3]},
                    "gdi_exclusion_verified": exclusion}

                def deliver():
                    if response in {"stale_identity", "stale_only"}:
                        self.display_checked.emit("other-request", {**evidence, "error_code": "stale"})
                        events.append("stale-identity-emitted")
                    if response == "generation_changed":
                        self.session.generation += 1
                    if response == "owner_changed":
                        self.session.activate(resumed=True)
                    if response != "stale_only":
                        self.display_checked.emit(identity, evidence)

                schedule(1, deliver)
                return identity

        class Session:
            def __init__(self, cache):
                if failure == "session_constructor":
                    raise RuntimeError("constructor private path")
                self.ready, self.failed = Signal(), Signal()
                self.generation = 0
                self.window = None
                self.windows = []
                self.is_suspended = False
                self.closed = False
                self.native_cleanup_errors = []
                self.resume_count = 0
                sessions.append(self)

            def activate(self, *, resumed=False):
                self.generation += 1
                self.window = Window(self, resumed=resumed)
                self.windows.append(self.window)
                self.ready.emit(self.generation)

            def load(self, model):
                events.append("load")
                if failure == "synchronous":
                    self.failed.emit(self.generation, "preparation_failed")
                elif failure == "asynchronous":
                    schedule(1, lambda: self.failed.emit(self.generation, "native_preflight_failed"))
                elif failure == "exception":
                    raise RuntimeError("private model path must not enter a diagnostic")
                elif failure != "never_ready":
                    schedule(1, self.activate)
                if scenario == "stale_failure":
                    schedule(2, lambda: self.failed.emit(self.generation - 1, "stale-failure"))
                elif scenario == "screen_change_early":
                    schedule(10, lambda: watchers[0].changed.emit(watchers[0].report()))
                elif scenario == "screen_failure":
                    schedule(10, lambda: watchers[0].failed.emit("unavailable"))
                elif scenario == "suspend_early":
                    schedule(10, powers[0].suspended.emit)
                elif scenario in {"power_recovery", "no_resume"}:
                    schedule(75, powers[0].suspended.emit)
                    if scenario == "power_recovery":
                        schedule(100, powers[0].resumed.emit)
                elif scenario == "screen_change_observed":
                    schedule(75, lambda: watchers[0].changed.emit(watchers[0].report()))
                elif scenario == "event_flood":
                    schedule(75, lambda: [watchers[0].changed.emit(watchers[0].report())
                                         for _ in range(129)])

            def suspend(self):
                if self.closed:
                    return
                events.append("suspend")
                self.is_suspended = True
                self.generation += 1
                self.window.stop()
                self.window = None

            def resume(self):
                if self.closed:
                    return
                events.append("resume")
                self.is_suspended = False
                self.resume_count += 1
                schedule(1, lambda: self.activate(resumed=True))

            def close(self):
                if not self.closed:
                    events.append("session-close")
                    self.closed = True
                    for window in self.windows:
                        window.stop()
                    self.window = None

            def shutdown(self, timeout):
                events.append(("shutdown", timeout))
                self.close()
                if cleanup_error:
                    self.native_cleanup_errors.append(cleanup_error)
                return shutdown

            def lifecycle_report(self):
                return {"resume_rebuilds": self.resume_count}

        monkeypatch.setattr(probe, "ensure_process_lifetime", lambda: events.append("job-ready"))
        monkeypatch.setattr(probe, "QApplication", App)
        monkeypatch.setattr(probe, "QTimer", Timer)
        monkeypatch.setattr(probe, "ScreenEvents", Screens)
        monkeypatch.setattr(probe, "PowerEvents", Power)
        monkeypatch.setattr(probe, "AvatarSession", Session)
        monkeypatch.setattr(probe.time, "monotonic", lambda: clock["now"] / 1000)
        result = probe.avatar_display_probe(Path("explicit-fixture.model3.json"), tmp_path / ".local/data",
            monitor_indices=monitor_indices, observe_seconds=observe_seconds, timeout_ms=timeout_ms)
        return result, events

    return run


def assert_closed(run_display, events):
    assert all(item.closed for item in run_display.powers + run_display.watchers)
    assert "timer-stop" in events
    assert "screens-close" in events and "power-close" in events
    assert ("shutdown", 8.0) in events


def test_valid_owned_diagnostic_preserves_physical_gate_separation(run_display):
    report, events = run_display()
    assert report["framebuffers_verified"] and report["gdi_exclusion_verified"]
    assert not report["mixed_dpi_framebuffers_verified"]
    assert len(report["checks"]) == 1
    assert not any(report[key] for key in PHYSICAL_FLAGS)
    assert report["owned_workers_stopped"]
    assert_closed(run_display, events)


def test_distinct_synthetic_scales_cover_calculation_without_physical_acceptance(run_display):
    report, events = run_display(monitors=2)
    assert report["mixed_dpi_framebuffers_verified"]
    assert [item["monitor_index"] for item in report["checks"]] == [0, 1]
    assert not any(report[key] for key in PHYSICAL_FLAGS)
    assert_closed(run_display, events)


def test_selected_monitor_order_is_preserved_and_only_those_checks_execute(run_display):
    report, _ = run_display(monitors=2, monitor_indices=[1])
    assert [item["monitor_index"] for item in report["checks"]] == [1]
    assert len(report["checks"]) == 1


def test_unavailable_monitor_fails_before_any_capture_request(run_display):
    report, events = run_display(monitor_indices=[7])
    assert report["error_code"] == "monitor_unavailable"
    assert not report["checks"]
    assert not any(type(item) is tuple and item[0] == "display-request" for item in events)
    assert_closed(run_display, events)


@pytest.mark.parametrize("failure,code,exec_started", [
    ("synchronous", "preparation_failed", False),
    ("asynchronous", "native_preflight_failed", True),
    ("exception", "display_probe_failed", False),
    ("never_ready", "display_timeout", True),
    ("not_rendered", "display_timeout", True),
])
def test_startup_failure_is_bounded_and_early_quit_never_enters_exec(run_display, failure, code,
                                                                 exec_started):
    report, events = run_display(failure=failure)
    assert report["error_code"] == code
    assert ("exec" in events) is exec_started
    assert "private" not in json.dumps(report)
    assert not report["gdi_exclusion_verified"]
    assert not any(report[key] for key in PHYSICAL_FLAGS)
    assert_closed(run_display, events)


def test_stale_failure_generation_is_ignored(run_display):
    report, _ = run_display(scenario="stale_failure")
    assert "error_code" not in report
    assert report["framebuffers_verified"]


def test_stale_display_identity_cannot_reject_or_commit_the_current_request(run_display):
    report, events = run_display(response="stale_identity")
    assert "stale-identity-emitted" in events
    assert "error_code" not in report
    assert report["checks"][0]["evidence"]["error_code"] is None
    assert report["framebuffers_verified"]


def test_only_stale_responses_leave_request_owned_until_bounded_timeout(run_display):
    report, events = run_display(response="stale_only")
    assert report["error_code"] == "display_timeout"
    assert not report["checks"]
    assert_closed(run_display, events)


@pytest.mark.parametrize("response", ["generation_changed", "owner_changed"])
def test_owner_or_generation_change_during_diagnostic_refuses_old_evidence(run_display, response):
    report, events = run_display(response=response)
    assert report["error_code"] == "display_owner_changed"
    assert not report["checks"]
    assert not report["framebuffers_verified"]
    assert_closed(run_display, events)


def test_rejected_display_command_fails_visibly(run_display):
    report, events = run_display(response="rejected")
    assert report["error_code"] == "display_probe_rejected"
    assert not report["checks"]
    assert_closed(run_display, events)


def test_renderer_error_and_monitor_scale_mismatch_are_failures(run_display):
    report, _ = run_display(evidence_error="gdi_crop_failed")
    assert report["error_code"] == "gdi_crop_failed"
    assert not report["gdi_exclusion_verified"]
    report, _ = run_display(ratio_offset=0.25)
    assert report["error_code"] == "monitor_scale_mismatch"
    assert not report["checks"][0]["monitor_scale_matches"]
    assert not report["framebuffers_verified"]


@pytest.mark.parametrize("option", ["framebuffer", "restored"])
def test_wrong_framebuffer_or_unrestored_geometry_cannot_pass_framebuffer_gate(run_display, option):
    report, _ = run_display(**{option: False})
    assert not report["framebuffers_verified"]
    assert not report["mixed_dpi_framebuffers_verified"]


def test_capture_exclusion_failure_is_separate_from_dimension_evidence(run_display):
    report, _ = run_display(exclusion=False)
    assert report["framebuffers_verified"]
    assert not report["gdi_exclusion_verified"]
    assert not report["all_capture_backends_verified"]


@pytest.mark.parametrize("option,value", [("shutdown", False), ("cleanup_error", "NativeCleanupError")])
def test_process_and_native_cleanup_are_required_for_any_success_claim(run_display, option, value):
    report, events = run_display(**{option: value})
    assert len(report["checks"]) == 1
    assert not report["framebuffers_verified"] and not report["gdi_exclusion_verified"]
    assert_closed(run_display, events)


@pytest.mark.parametrize("scenario,code", [
    ("screen_change_early", "display_changed_during_check"),
    ("screen_failure", "display_unavailable"),
    ("suspend_early", "display_interrupted_by_suspend"),
])
def test_diagnostics_retire_on_screen_changes_or_suspend_before_observation(run_display, scenario,
                                                                        code):
    report, events = run_display(scenario=scenario)
    assert report["error_code"] == code
    assert not report["gdi_exclusion_verified"]
    assert not any(report[key] for key in PHYSICAL_FLAGS)
    assert_closed(run_display, events)


def test_native_event_observer_records_events_without_setting_physical_acceptance(run_display):
    report, events = run_display(scenario="screen_change_observed", observe_seconds=1)
    assert "error_code" not in report
    assert [item["kind"] for item in report["native_events"]] == ["qt_screen_change"]
    assert 0 <= report["native_events"][0]["elapsed_seconds"] <= 1
    assert not any(report[key] for key in PHYSICAL_FLAGS)
    assert_closed(run_display, events)


def test_native_event_flood_is_bounded_and_closes_retained_observers(run_display):
    report, events = run_display(scenario="event_flood", observe_seconds=1)
    assert report["error_code"] == "native_event_limit"
    assert len(report["native_events"]) == 128
    assert not report["framebuffers_verified"]
    assert_closed(run_display, events)


def test_native_power_recovery_requires_new_visible_generation_and_cleanup(run_display):
    report, events = run_display(scenario="power_recovery", observe_seconds=1)
    assert report["native_power_recoveries_observed"] == 1
    assert [item["kind"] for item in report["native_events"]] == [
        "windows_suspend_notification", "windows_resume_notification", "native_power_recovery"]
    recovery = report["native_events"][-1]["details"]
    assert recovery["native_cleanup_confirmed"] and recovery["geometry_preserved"]
    assert not any(report[key] for key in PHYSICAL_FLAGS)
    assert_closed(run_display, events)


@pytest.mark.parametrize("key", CLOSE_KEYS)
def test_power_recovery_missing_native_close_proof_is_not_counted(run_display, key):
    report, events = run_display(scenario="power_recovery", observe_seconds=1, missing_proof=key)
    assert report["error_code"] == "unverified_native_cleanup"
    assert report["native_power_recoveries_observed"] == 0
    assert not report["framebuffers_verified"]
    assert_closed(run_display, events)


def test_power_recovery_with_changed_geometry_does_not_count_as_recovered(run_display):
    report, events = run_display(scenario="power_recovery", observe_seconds=1,
                                 resume_geometry_change=True)
    assert report.get("error_code")
    assert report["native_power_recoveries_observed"] == 0
    assert not report["framebuffers_verified"]
    assert_closed(run_display, events)


def test_suspend_without_resume_reaches_deadline_and_preserves_unaccepted_gates(run_display):
    report, events = run_display(scenario="no_resume", observe_seconds=1)
    assert report["error_code"] == "display_timeout"
    assert report["native_power_recoveries_observed"] == 0
    assert not any(report[key] for key in PHYSICAL_FLAGS)
    assert_closed(run_display, events)


def test_session_constructor_failure_releases_previously_registered_watchers(run_display):
    try:
        run_display(failure="session_constructor")
    except RuntimeError:
        pass
    assert run_display.powers and run_display.watchers
    assert all(item.closed for item in run_display.powers + run_display.watchers)


@pytest.mark.parametrize("seconds", [True, -1, 301, float("nan"), float("inf"), None, "1"])
def test_observation_duration_admission_never_reaches_native_startup(tmp_path, monkeypatch, seconds):
    monkeypatch.setattr(probe, "ensure_process_lifetime", lambda: pytest.fail("native startup"))
    with pytest.raises(ValueError):
        probe.avatar_display_probe(Path("fixture.model3.json"), tmp_path / ".local/data",
                                   observe_seconds=seconds)


@pytest.mark.parametrize("timeout", [True, 999, 300001, 1000.0, None])
def test_timeout_admission_never_reaches_native_startup(tmp_path, monkeypatch, timeout):
    monkeypatch.setattr(probe, "ensure_process_lifetime", lambda: pytest.fail("native startup"))
    with pytest.raises(ValueError):
        probe.avatar_display_probe(Path("fixture.model3.json"), tmp_path / ".local/data",
                                   timeout_ms=timeout)


@pytest.mark.parametrize("indices", [[], (), [0, 0], [True], [-1], [64], [0.0], "0",
                                    list(range(9))])
def test_monitor_selection_admission_never_reaches_native_startup(tmp_path, monkeypatch, indices):
    monkeypatch.setattr(probe, "ensure_process_lifetime", lambda: pytest.fail("native startup"))
    with pytest.raises(ValueError):
        probe.avatar_display_probe(Path("fixture.model3.json"), tmp_path / ".local/data",
                                   monitor_indices=indices)


@pytest.mark.parametrize("selected", ["../outside", ".local/../outside", "unselected-data"])
def test_explicit_data_path_cannot_escape_repository_local_storage(tmp_path, monkeypatch, selected):
    monkeypatch.setattr(crash_fixture, "_repository", lambda: tmp_path)
    monkeypatch.setattr(probe, "ensure_process_lifetime", lambda: pytest.fail("native startup"))
    with pytest.raises(ValueError):
        probe.avatar_display_probe(Path("fixture.model3.json"), tmp_path / selected)


def test_reparse_resolution_alias_is_rejected_before_native_startup(tmp_path, monkeypatch):
    selected = tmp_path / ".local/alias"
    original = Path.resolve
    monkeypatch.setattr(Path, "resolve", lambda value, *args, **kwargs:
                        tmp_path / "outside" if value == selected else original(value, *args, **kwargs))
    monkeypatch.setattr(crash_fixture, "_repository", lambda: tmp_path)
    monkeypatch.setattr(probe, "ensure_process_lifetime", lambda: pytest.fail("native startup"))
    with pytest.raises(ValueError):
        probe.avatar_display_probe(Path("fixture.model3.json"), selected)
