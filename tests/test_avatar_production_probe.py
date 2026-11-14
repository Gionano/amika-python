"""Production diagnostic ownership and evidence fences with no native devices."""

import heapq
import json
from types import SimpleNamespace

import pytest
from PySide6.QtCore import QObject, Signal as QtSignal
from PySide6.QtGui import QImage

from amika.avatar import crash_fixture, production_probe as probe
from amika.avatar.playback_events import PlaybackEventMirror
from amika.avatar.animation_events import MotionHandle
from scripts import probe_production_avatar as script


class Signal:
    def __init__(self):
        self.callbacks = []

    def connect(self, callback):
        self.callbacks.append(callback)

    def disconnect(self, callback):
        self.callbacks.remove(callback)

    def emit(self, *args):
        for callback in tuple(self.callbacks):
            callback(*args)


class Speech:
    def queue(self, cue):
        return True

    def cancel(self, speech_id=None):
        pass


def selection(tmp_path):
    return {"backend": "native-core", "core_dll": str(tmp_path / "Core.dll"),
        "core_sha256": "a" * 64, "shader_dir": str(tmp_path / "shaders"),
        "bank_directory": None, "bank": None,
        "framing": {"profile": "standard", "show_wings": True, "body_mode": "full"}}


def test_evidence_retains_unique_frame_measurement():
    report = {"renderer_backend": "native-core", "frames": 12,
        "unique_rendered_frames": 10, "render_elapsed_seconds": 2.,
        "unique_rendered_fps": 4.5, "expression_count": 0}
    evidence = probe._evidence(SimpleNamespace(report=lambda: report,
        get_expressions=lambda: ()), 1)
    assert evidence["unique_rendered_frames"] == 10
    assert evidence["render_elapsed_seconds"] == 2.
    assert evidence["unique_rendered_fps"] == 4.5


@pytest.fixture
def run_fixture(tmp_path, monkeypatch):
    monkeypatch.setattr(crash_fixture, "_repository", lambda: tmp_path)

    def run(*, load_failure=None, shutdown=True, cleanup_error=False,
            missing_proof=None, context_rejected=False, geometry_changed=False,
            reject_stale=True, omit_ack=False, snapshots=False, switches=2,
            no_ready=False, wrong_position=False, wrong_mouth=False,
            requested_bank=False, bank_loaded=False, expressions=(),
            expression_rejected=False, expression_ack_missing=False,
            wrong_expression_ack=False, expression_not_owned=False,
            expression_not_evaluated=False, expression_not_presented=False,
            clear_not_cleared=False, clear_still_owned=False,
            recovered_expressions=None,
            unknown_expression_accepted=False, wrong_framing=False,
            diagnostic_motion=False, motion_wrong_owner=False, motion_wrong_user=False,
            motion_wrong_sequence=False, motion_cancel_rejected=False,
            motion_future_event=False, motion_stale_accepted=False,
            motion_wrong_virtual=False, motion_native_count_changed=False,
            late_retired_motion=False, motion_future_late=False, motion_wrong_event_time=False):
        queue, windows, sessions, events = [], [], [], []
        clock = {"now": 0., "sequence": 0, "running": False, "quit": False}

        def schedule(delay, callback):
            clock["sequence"] += 1
            heapq.heappush(queue, (clock["now"] + delay, clock["sequence"], callback))

        class App:
            def setQuitOnLastWindowClosed(self, value):
                assert value is False

            def exec(self):
                events.append("exec")
                clock.update(running=True, quit=False)
                for _ in range(10000):
                    if clock["quit"]:
                        clock["running"] = False
                        return 0
                    assert queue, "Diagnostic cannot strand an unbounded Qt loop"
                    clock["now"], _, callback = heapq.heappop(queue)
                    callback()
                raise AssertionError("Diagnostic did not terminate within fixture bound")

            def quit(self):
                events.append("quit")
                if clock["running"]:
                    clock["quit"] = True

        class Timer:
            def __init__(self):
                self.timeout = Signal()
                self.active = False

            def setInterval(self, value):
                self.interval = value / 1000

            def start(self):
                self.active = True
                schedule(self.interval, self.fire)

            def fire(self):
                if not self.active:
                    return
                for window in windows:
                    if not window.process.stopped:
                        window.frames += 1
                        window.sample = window.mirror.sample(wall_time=clock["now"])
                        window.advance_motion()
                self.timeout.emit()
                if self.active:
                    schedule(self.interval, self.fire)

            def stop(self):
                self.active = False
                events.append("timer-stopped")

        class Window(QObject):
            playback_applied = QtSignal(int)
            overlay_configured = QtSignal(object)
            expression_applied = QtSignal(str)
            motion_started = QtSignal(object)
            motion_cancelled = QtSignal(object)
            animation_events = QtSignal(object)
            failed = QtSignal(str)
            closed = QtSignal()

            def __init__(self, session, generation):
                super().__init__()
                self.session, self.generation = session, generation
                self.frames = self.count = 0
                self.mirror = PlaybackEventMirror(Speech(), model_session=generation)
                self.sample = self.mirror.sample(wall_time=clock["now"])
                self.process = SimpleNamespace(stopped=False)
                self.shutdown_flags = {}
                self.render_ready = True
                self.geometry = [100, 200, 420, 620]
                self.expressions = (tuple(recovered_expressions)
                    if session.recoveries and recovered_expressions is not None else tuple(expressions))
                self.expression = None
                self.expression_started = 0.
                self.motion_owner = object()
                self.motion_generation = self.event_sequence = self.motion_event_count = 0
                self.motion = None
                self.virtual = {"parameters": {}, "parts": {}}
                self.framing = {"show_wings": True, "body_mode": "full",
                    "wing_parameter_available": False, "hidden_part_count": 0}
                windows.append(self)

            def isVisible(self):
                return not self.process.stopped

            def report(self):
                position = self.sample.voice_position
                mouth = self.sample.mouth_level
                if wrong_position and self.sample.speaking:
                    position = .88
                if wrong_mouth and self.sample.speaking:
                    mouth = .9
                return {"renderer_backend": "native-core", "frames": self.frames,
                    "authored_evaluations": self.frames, "geometry": self.geometry,
                    "error_type": None, "resource_cleanup_error_type": None,
                    "playback_event_count": self.count, "bank_loaded": bank_loaded,
                    "expression_count": len(self.expressions),
                    "part_count": 220, "parameter_count": 281 if motion_native_count_changed
                        and self.motion_generation else 279,
                    "motion_groups": {"Diagnostic": 1} if diagnostic_motion else {},
                    "motion_event_count": self.motion_event_count, "motion_callback_error_count": 0,
                    "virtual_parameter_count": 2 if diagnostic_motion else 0,
                    "virtual_part_count": 0, "virtual_state_sample": self.virtual,
                    "expression_state": {} if self.expression is None else {
                        "name": self.expression, "controller_owned": (clear_still_owned
                            if self.expression == "neutral" else not expression_not_owned),
                        "evaluated_generation": self.frames,
                        "presented": not expression_not_presented,
                        "authored_evaluations": 0 if expression_not_evaluated else self.frames,
                        "elapsed_seconds": clock["now"] - self.expression_started,
                        "fade_in_seconds": 0 if self.expression == "neutral" else .025,
                        "parameter_count": 0 if self.expression == "neutral" else 1,
                        "parameter_sample": {} if self.expression == "neutral" else {"ParamEyeLOpen": .7},
                        **({"cleared": not clear_not_cleared} if self.expression == "neutral" else {})},
                    "native_framing": dict(self.framing),
                    "playback_sample": {"speaking": self.sample.speaking,
                        "voice_position": position, "mouth_level": mouth}}

            def configure_overlay(self, **options):
                if not wrong_framing:
                    self.framing.update(options)
                if not omit_ack:
                    schedule(.001, lambda: self.overlay_configured.emit(dict(options)))
                return True

            def get_expressions(self):
                return self.expressions

            def set_expression(self, name):
                clearing = name is None or name in ("neutral", "netral")
                if not clearing and name not in self.expressions:
                    if unknown_expression_accepted:
                        return True
                    raise ValueError("Expression is unavailable")
                if expression_rejected:
                    raise RuntimeError("Expression queue unavailable")
                self.expression = "neutral" if clearing else name
                self.expression_started = clock["now"]
                if not expression_ack_missing:
                    schedule(.001, lambda: self.expression_applied.emit(
                        "wrong" if wrong_expression_ack else self.expression))

            def send_playback_event(self, event):
                if event["model_session"] != self.generation:
                    return not reject_stale
                accepted = self.mirror.handle(event, wall_time=clock["now"])
                if accepted:
                    self.count += 1
                    if not omit_ack:
                        schedule(.001, lambda: self.playback_applied.emit(event["sequence"]))
                return accepted

            def start_motion(self, group, index=0, **options):
                assert group == "Diagnostic" and index == 0 and options == {
                    "track": "action", "loop": False, "weight": 1.}
                self.motion_generation += 1
                self.motion = {"generation": self.motion_generation,
                    "started": clock["now"], "emitted": [], "cancelled": False}
                handle = MotionHandle(self.generation, "action", self.motion_generation,
                    None if motion_wrong_owner else self.motion_owner)
                schedule(.001, lambda: self.motion_started.emit(handle))
                return f"motion-{self.motion_generation}"

            def emit_motion(self, values, generation=None):
                self.event_sequence += 1
                self.motion_event_count += len(values)
                self.animation_events.emit({"model_session": self.generation,
                    "frame_generation": self.frames,
                    "sequence": self.event_sequence + (1 if motion_wrong_sequence else 0),
                    "events": [{"kind": kind, "track": "action",
                        "generation": self.motion_generation if generation is None else generation,
                        "time": clock["now"] - (.2 if motion_wrong_event_time
                            and value == "amika-diagnostic:first" else 0), "value": value,
                        "reason": "natural" if kind == "finished" else None} for kind, value in values]})

            def advance_motion(self):
                motion = self.motion
                if motion is None or motion["cancelled"]:
                    self.virtual = {"parameters": {}, "parts": {}}
                    return
                self.virtual = {"parameters": {"ParamAmikaDiagnostic": 0 if motion_wrong_virtual else 5.5,
                    "PartAmikaDiagnostic": 2.5}, "parts": {}}
                values = []
                elapsed = clock["now"] - motion["started"]
                for offset, kind, value in ((0, "began", None),
                        (.1, "user", "wrong" if motion_wrong_user else "amika-diagnostic:first"),
                        (.3, "user", "amika-diagnostic:second"), (.5, "finished", None)):
                    if elapsed >= offset and offset not in motion["emitted"]:
                        motion["emitted"].append(offset)
                        values.append((kind, value))
                if values:
                    self.emit_motion(values, motion["generation"])
                if .5 in motion["emitted"]:
                    self.motion = None

            def cancel_motion(self, handle, **options):
                if handle._owner is not self.motion_owner or handle.model_session != self.generation:
                    return motion_stale_accepted
                if motion_cancel_rejected:
                    return False
                assert options == {"fade_out": 0.}
                self.motion["cancelled"] = True
                schedule(.001, lambda: self.motion_cancelled.emit(handle))
                if motion_future_event or motion_future_late:
                    schedule(.7 if motion_future_late else .04,
                        lambda: self.emit_motion([("user", "amika-diagnostic:second")],
                        handle.generation))
                return True

            def retire_playback(self, code):
                events.append("retired-playback")

            def probe_context_loss(self):
                if context_rejected:
                    return False
                self.session.recoveries += 1
                self.session.load("recovered.model3.json")
                if geometry_changed:
                    self.session.window.geometry = [101, 200, 420, 620]
                return True

            def close(self):
                self.process.stopped = True
                self.shutdown_flags = {key: key != missing_proof for key in probe.CLOSE_KEYS}
                self.shutdown_flags["cleanup_error_type"] = "CleanupError" if cleanup_error else None
                self.closed.emit()
                if late_retired_motion:
                    self.animation_events.emit({"untrusted": "retired-model"})

        class Session:
            def __init__(self, root, **options):
                assert options["renderer_selection"]["backend"] == "native-core"
                assert options["renderer_settings"] == tmp_path / ".local" / "data"
                self.root, self.options = root, options
                self.ready, self.failed = Signal(), Signal()
                self.generation = self.recoveries = 0
                self.native_cleanup_errors = ["CleanupError"] if cleanup_error else []
                self.window = None
                sessions.append(self)

            def load(self, path):
                events.append("load")
                if load_failure:
                    self.failed.emit(self.generation, load_failure)
                    return
                if no_ready:
                    return
                if self.window is not None:
                    self.window.close()
                self.generation += 1
                self.window = Window(self, self.generation)
                self.ready.emit(self.generation)

            def close(self):
                if self.window is not None:
                    self.window.close()
                events.append("session-close")

            def shutdown(self, timeout):
                assert timeout == 8
                events.append("shutdown")
                if snapshots:
                    (self.root / "amika-avatar-retained").mkdir(parents=True)
                return shutdown

            def lifecycle_report(self):
                return {"automatic_recovery_succeeded": self.recoveries}

        monkeypatch.setattr(probe, "AvatarSession", Session)
        monkeypatch.setattr(probe, "QTimer", Timer)
        monkeypatch.setattr(probe.time, "monotonic", lambda: clock["now"])
        paths = SimpleNamespace(root=tmp_path / ".local" / "data")
        selected = selection(tmp_path)
        if requested_bank:
            selected["bank_directory"] = str(tmp_path / "explicit-bank")
        result = probe.run_production_probe(App(), paths, "first.model3.json", selected,
            switch_models=[f"model-{number}.model3.json" for number in range(switches)],
            timeout=20 if diagnostic_motion else 5)
        return result, events, sessions, windows

    return run


def test_fixture_frame_owner_requires_generation_end_final_pause_and_drain():
    player = probe._FixturePcmPlayer()
    positions, completed = [], []
    player.position_changed.connect(lambda identity, position: positions.append(position))
    player.finished.connect(completed.append)
    token = player.begin("test")
    assert player.consume(token, 1600) is None
    assert positions[-1] == 0 and completed == []
    assert player.consume(token, 7200) is None
    assert positions[-1] == .25
    assert player.consume(token, 22400) is None and completed == []
    assert player.clock.identity == token
    result = player.consume(token, 22400, drained=True)
    assert result.played and completed == [result]
    assert player.clock.identity is None
    assert player.consume(token, 22400, drained=True) is False


def test_fixture_mute_fences_late_progress_without_opening_a_sink():
    player = probe._FixturePcmPlayer()
    completed = []
    player.finished.connect(completed.append)
    token = player.begin("cancelled")
    player.consume(token, 7200)
    result = player.cancel(muted=True)
    assert result.played is False and result.reason == "muted"
    assert completed == [result] and player.clock.mute_revision == 1
    assert player.consume(token, 22400, drained=True) is False
    assert completed == [result]
    assert not hasattr(player, "worker")


def test_valid_requires_complete_route_and_preserves_hardware_limits(run_fixture):
    result, events, sessions, windows = run_fixture()
    assert result["valid"] is True
    assert result["model_switching_verified"] is True
    assert result["controlled_context_recovery_verified"] is True
    assert len(result["selections"]) == 3 and len(windows) == 4
    assert len(result["playback"]) == 9 and result["playback_event_count"] == 10
    assert result["playback"][2]["sample"]["mouth_level"] == .7
    assert result["playback"][-1]["sample"]["mouth_level"] == 0
    assert result["consumed_pcm_fixture"] is True
    assert all(result[name] is False for name in ("physical_audio_verified",
        "device_playback_coupled", "driver_reset_verified", "full_animation_parity",
        "physical_suspend_resume_verified", "migration_complete"))
    assert events[-1] == "shutdown" and len(sessions) == 1


def test_no_optional_switch_does_not_claim_switch_acceptance(run_fixture):
    result, _, _, _ = run_fixture(switches=0)
    assert result["valid"] is True and result["model_switching_verified"] is False


def test_original_model_route_does_not_claim_diagnostic_motion(run_fixture):
    result, _, _, _ = run_fixture()
    assert result["valid"] is True and result["motion_checks"] == []
    assert all(result[name] is False for name in ("diagnostic_motion_selected",
        "motion_commands_verified", "motion_events_verified", "virtual_parameters_verified"))


def test_declared_diagnostic_motion_requires_owned_painted_events_and_virtual_state(run_fixture):
    result, _, _, windows = run_fixture(diagnostic_motion=True, late_retired_motion=True)
    assert result["valid"] is True
    assert result["diagnostic_motion_selected"] is True and len(result["motion_checks"]) == 4
    for check in result["motion_checks"]:
        natural = check["natural"]
        assert natural["parameter_count"] == 279 and natural["part_count"] == 220
        assert natural["virtual_state_sample"] == {"parameters": {
            "ParamAmikaDiagnostic": 5.5, "PartAmikaDiagnostic": 2.5}, "parts": {}}
        assert [event["kind"] for event in natural["events"]] == ["began", "user", "user", "finished"]
        assert [event["value"] for event in natural["events"] if event["kind"] == "user"] == [
            "amika-diagnostic:first", "amika-diagnostic:second"]
        batches = natural["painted_batches"]
        assert [batch["sequence"] for batch in batches] == [1, 2, 3, 4]
        assert all(batch["model_session"] == check["model_session"]
            and batch["frame_generation"] <= natural["presented_authored_evaluations"] for batch in batches)
        assert check["cancel_acknowledged"] and check["future_events_suppressed"]
        assert [event["kind"] for event in check["cancel_events_before_ack"]] == ["began"]
        assert check["cancel_observation"]["after_ack_seconds"] >= .55
        assert check["event_count"] == 5 and check["callback_error_count"] == 0
    assert len(result["motion_stale_handles"]) == 3 and result["retired_motion_events_ignored"] > 0
    assert all(window.process.stopped for window in windows)
    assert result["physical_audio_verified"] is False


@pytest.mark.parametrize(("option", "code"), [
    ("motion_wrong_owner", "production_motion_handle_invalid"),
    ("motion_wrong_user", "production_motion_natural_events_invalid"),
    ("motion_wrong_event_time", "production_motion_natural_events_invalid"),
    ("motion_wrong_sequence", "production_motion_event_invalid"),
    ("motion_cancel_rejected", "production_motion_cancel_rejected"),
    ("motion_future_event", "production_motion_event_after_cancel"),
    ("motion_stale_accepted", "production_motion_stale_handle_accepted"),
    ("motion_wrong_virtual", "production_timeout"),
    ("motion_native_count_changed", "production_motion_native_catalogue_changed"),
])
def test_diagnostic_motion_cannot_accept_unowned_incomplete_or_retired_results(run_fixture, option, code):
    result, events, _, _ = run_fixture(diagnostic_motion=True, **{option: True})
    assert result["valid"] is False and result["error_code"] == code
    assert result["motion_commands_verified"] is False
    assert events[-1] == "shutdown"
    assert result["failed_phase"] in ("motion", "switching")
    assert result["failure_reports"]
    assert all("virtual_state_sample" in report and "motion_event_count" in report
        for report in result["failure_reports"])


def test_cancelled_motion_remains_fenced_after_motion_check_completes(run_fixture):
    result, _, _, _ = run_fixture(diagnostic_motion=True, motion_future_late=True)
    assert result["valid"] is False
    assert result["error_code"] == "production_motion_event_after_cancel"
    assert result["motion_checks"]  # First check completed before the late event.
    assert result["failed_phase"] != "motion"


def test_all_admitted_expressions_require_acknowledged_composed_frames_on_each_owner(run_fixture):
    names = ("neutral", "wink")
    result, _, _, windows = run_fixture(expressions=names)
    assert result["valid"] and result["expressions_verified"]
    assert result["expression_catalogue_preserved"]
    assert len(result["expression_checks"]) == len(names) * len(windows)
    assert [value["expression_names"] for value in result["selections"]] == [list(names)] * 3
    assert result["recovered"]["expression_names"] == list(names)
    for value in result["expression_checks"]:
        assert value["acknowledged"]
        if value["name"] == "neutral":
            assert value["operation"] == "clear" and value["controller_state"]["cleared"]
            assert not value["controller_state"]["controller_owned"]
        else:
            assert value["operation"] == "start" and value["controller_state"]["controller_owned"]
        assert value["controller_state"]["authored_evaluations"] > 16
        assert value["controller_state"]["elapsed_seconds"] >= value["controller_state"]["fade_in_seconds"]
        assert value["full_visual_parity"] is False


def test_empty_catalogue_does_not_claim_expression_acceptance(run_fixture):
    result, _, _, _ = run_fixture()
    assert result["valid"] and result["expression_checks"] == []
    assert not result["expressions_verified"]


@pytest.mark.parametrize("field", ["clear_not_cleared", "clear_still_owned",
    "expression_ack_missing", "wrong_expression_ack", "expression_not_evaluated", "expression_not_presented"])
def test_neutral_acceptance_requires_cleared_acknowledged_evaluated_and_painted_state(run_fixture, field):
    result, _, _, _ = run_fixture(expressions=("neutral",), **{field: True})
    assert not result["valid"] and result["timeout_phase"] == "expression"
    assert not result["expressions_verified"]


def test_neutral_alias_uses_canonical_ack_while_preserving_selected_catalogue(run_fixture):
    result, _, _, windows = run_fixture(expressions=("wink", "netral"))
    assert result["valid"] and result["expression_catalogue_preserved"]
    clears = [value for value in result["expression_checks"] if value["operation"] == "clear"]
    assert len(clears) == len(windows)
    assert all(value["name"] == "netral" and value["controller_state"]["name"] == "neutral" for value in clears)


@pytest.mark.parametrize("field", ["expression_ack_missing", "wrong_expression_ack",
    "expression_not_owned", "expression_not_evaluated", "expression_not_presented"])
def test_expression_ack_and_later_controller_frame_are_both_required(run_fixture, field):
    result, _, _, _ = run_fixture(expressions=("wink",), **{field: True})
    assert result["valid"] is False and result["timeout_phase"] == "expression"
    assert not result["expressions_verified"]


@pytest.mark.parametrize("options,code", [
    ({"expression_rejected": True}, "production_expression_rejected"),
    ({"unknown_expression_accepted": True}, "production_unknown_expression_accepted"),
    ({"recovered_expressions": ("different",)}, "production_expression_catalogue_changed"),
])
def test_rejected_or_changed_expression_catalogue_never_commits_acceptance(run_fixture, options, code):
    result, _, _, _ = run_fixture(expressions=("wink",), **options)
    assert result["valid"] is False and result["error_code"] == code
    assert not result["expressions_verified"]


def test_control_ack_without_applied_framing_cannot_pass(run_fixture):
    result, _, _, _ = run_fixture(wrong_framing=True)
    assert result["valid"] is False and result["timeout_phase"] == "half"


@pytest.mark.parametrize("names,count", [(("wink",), 0), (("wink",), True),
    (("wink", "wink"), 2), (("",), 1), (("x" * 257,), 1), (("nul\x00",), 1)])
def test_expression_catalogue_rejects_inconsistent_or_unbounded_names(names, count):
    window = SimpleNamespace(get_expressions=lambda: names,
        report=lambda: {"expression_count": count})
    with pytest.raises(ValueError):
        probe._expression_catalogue(window)


@pytest.mark.parametrize("field", ["wrong_position", "wrong_mouth"])
def test_accepted_event_with_incorrect_consumed_sample_cannot_pass(run_fixture, field):
    result, _, _, _ = run_fixture(**{field: True})
    assert result["valid"] is False and result["timeout_phase"] == "voice"


@pytest.mark.parametrize("loaded", [False, True])
def test_explicit_bank_route_requires_bank_loading_evidence(run_fixture, loaded):
    result, _, _, _ = run_fixture(requested_bank=True, bank_loaded=loaded)
    assert result["valid"] is loaded


@pytest.mark.parametrize("field", probe.CLOSE_KEYS)
def test_stopped_renderer_without_all_native_release_proof_is_invalid(run_fixture, field):
    result, _, _, _ = run_fixture(missing_proof=field)
    assert result["owned_workers_stopped"] is True
    assert result["valid"] is False
    assert result["controlled_context_recovery_verified"] is False


@pytest.mark.parametrize("options", [{"shutdown": False}, {"cleanup_error": True}, {"snapshots": True}])
def test_failed_or_retained_owner_cleanup_cannot_commit_acceptance(run_fixture, options):
    result, events, _, _ = run_fixture(**options)
    assert result["valid"] is False and events[-1] == "shutdown"


@pytest.mark.parametrize(("options", "code"), [
    ({"load_failure": "invalid_model"}, "invalid_model"),
    ({"context_rejected": True}, "production_context_rejected"),
    ({"geometry_changed": True}, "production_recovery_geometry_changed"),
    ({"reject_stale": False}, "production_stale_model_failed"),
    ({"omit_ack": True}, "production_timeout"),
    ({"no_ready": True}, "production_timeout"),
])
def test_rejected_incomplete_or_unacknowledged_route_terminates_and_cleans(run_fixture, options, code):
    result, events, _, _ = run_fixture(**options)
    assert result["error_code"] == code and result["valid"] is False
    assert events[-1] == "shutdown"
    if options.get("load_failure"):
        assert "exec" not in events


@pytest.mark.parametrize("timeout", [True, 0, 4.9, 300.1, float("nan"), float("inf"), "90"])
def test_invalid_timeout_rejects_before_session_creation(tmp_path, timeout):
    with pytest.raises(ValueError):
        probe.run_production_probe(None, None, "model", selection(tmp_path), timeout=timeout)


@pytest.mark.parametrize("value", ["x", {}, tuple(range(9))])
def test_unbounded_or_invalid_switch_request_rejects_before_session(tmp_path, value):
    with pytest.raises(ValueError):
        probe.run_production_probe(None, None, "model", selection(tmp_path), switch_models=value)


def test_legacy_choice_rejects_before_session(tmp_path):
    with pytest.raises(ValueError):
        probe.run_production_probe(None, None, "model", {"backend": "legacy"})


@pytest.mark.parametrize("kind", ["outside", "traversal", "suffix", "existing"])
def test_probe_storage_rejects_unsafe_or_overwritten_screenshot(tmp_path, monkeypatch, kind):
    monkeypatch.setattr(crash_fixture, "_repository", lambda: tmp_path)
    output = tmp_path / ".local" / "probe.png"
    if kind == "outside":
        output = tmp_path / "probe.png"
    elif kind == "traversal":
        output = tmp_path / ".local" / ".." / ".local" / "probe.png"
    elif kind == "suffix":
        output = output.with_suffix(".jpg")
    elif kind == "existing":
        output.parent.mkdir()
        output.write_bytes(b"keep")
    with pytest.raises(ValueError):
        probe._local_path(output, screenshot=True)
    if kind == "existing":
        assert output.read_bytes() == b"keep"


def test_screenshot_collision_after_initial_admission_preserves_original(tmp_path, monkeypatch):
    monkeypatch.setattr(crash_fixture, "_repository", lambda: tmp_path)
    output = probe._local_path(tmp_path / ".local" / "new.png", screenshot=True)
    output.parent.mkdir()
    output.write_bytes(b"keep")
    image = QImage(8, 8, QImage.Format.Format_RGBA8888)
    image.fill(0)
    window = SimpleNamespace(grabFramebuffer=lambda: image)
    with pytest.raises(FileExistsError):
        probe._save_screenshot(window, output)
    assert output.read_bytes() == b"keep"


def test_source_wrapper_requires_new_report_before_starting_qt(tmp_path, monkeypatch):
    monkeypatch.setattr(crash_fixture, "_repository", lambda: tmp_path)
    output = tmp_path / ".local" / "preserve.json"
    output.parent.mkdir()
    output.write_text("keep", encoding="utf-8")
    calls = []
    monkeypatch.setattr(script, "ensure_process_lifetime", lambda: calls.append("lifetime"))
    with pytest.raises(SystemExit) as caught:
        script.main(["--model", "model.model3.json", "--dll", "Core.dll",
            "--sha256", "a" * 64, "--shaders", "shaders",
            "--data-dir", str(tmp_path / ".local" / "data"), "--report", str(output)])
    assert caught.value.code == 2 and calls == []
    assert output.read_text(encoding="utf-8") == "keep"


def test_source_wrapper_publishes_scoped_report_and_uses_valid_for_exit(tmp_path, monkeypatch):
    monkeypatch.setattr(crash_fixture, "_repository", lambda: tmp_path)
    monkeypatch.setattr(script, "ensure_process_lifetime", lambda: None)
    monkeypatch.setattr(script, "QApplication", SimpleNamespace(instance=lambda: object()))
    monkeypatch.setattr(script, "AppPaths", lambda root: SimpleNamespace(ensure=lambda: root))
    seen = []

    def run(app, paths, model, selected, **options):
        seen.append((paths, model, selected, options))
        return {"valid": False, "consumed_pcm_fixture": True, "physical_audio_verified": False}

    monkeypatch.setattr(script, "run_production_probe", run)
    output = tmp_path / ".local" / "new.json"
    assert script.main(["--model", "model.model3.json", "--dll", "Core.dll",
        "--sha256", "a" * 64, "--shaders", "shaders",
        "--data-dir", str(tmp_path / ".local" / "data"), "--report", str(output)]) == 1
    assert json.loads(output.read_text(encoding="utf-8"))["valid"] is False
    assert len(seen) == 1 and seen[0][2]["backend"] == "native-core"
