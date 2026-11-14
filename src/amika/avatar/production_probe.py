"""Explicit production-route diagnostic with a synthetic consumed-PCM owner.

The fixture owns no audio device. Native Core, Qt rendering, selected asset
admission, IPC, model replacement and context recovery use the normal route.
"""

from copy import deepcopy
import math
import os
from pathlib import Path
import time

from PySide6.QtCore import QByteArray, QBuffer, QIODevice, QObject, QTimer, Signal

from amika.audio.clock import PlaybackClock
from amika.ui.avatar_loader import AvatarSession
from amika.ui.avatar_playback import AvatarPlaybackRelay
from .animation_events import MotionHandle, animation_batch, motion_handle_to_wire, virtual_state_sample
from .renderer_selection import renderer_selection as admit_selection
from .expression_map import expression_selection


CLOSE_KEYS = ("window_closed", "sdk_owner_released", "snapshot_pins_released")
_CUE = {"emotion": "senang", "rhythm": {"step": .02,
    "envelope": [.7] * 50, "events": []}}
_DIAGNOSTIC_USERS = ("amika-diagnostic:first", "amika-diagnostic:second")
_DIAGNOSTIC_VIRTUAL = {"ParamAmikaDiagnostic": 5.5, "PartAmikaDiagnostic": 2.5}


class _DiagnosticMotionCheck:
    """Opt in only through the selected model's explicit Diagnostic group.

    The two known UserData strings remain opaque. Event admission and painted
    report fences prove delivery; they never execute model-authored text.
    """

    def __init__(self, window, model_session, *, active, failed, clock=None):
        self.window, self.model_session = window, model_session
        self.active, self.failed = active, failed
        self.clock = time.monotonic if clock is None else clock
        groups = window.report().get("motion_groups", {})
        self.enabled = isinstance(groups, dict) and "Diagnostic" in groups
        if self.enabled and (type(groups["Diagnostic"]) is not int
                or not 1 <= groups["Diagnostic"] <= 64):
            raise ValueError("Invalid selected Diagnostic motion catalogue.")
        self.phase, self.error = "idle", None
        self.handles, self.batches = [], []
        self.sequence = self.frame_generation = self.retired_events = 0
        self.virtual_sample = None
        self.summary = None
        for name, callback in (("motion_started", self.started),
                ("motion_cancelled", self.cancelled), ("animation_events", self.events)):
            signal = getattr(window, name, None)
            if hasattr(signal, "connect"):
                signal.connect(callback)
            elif self.enabled:
                raise ValueError("The selected motion requires owned native event signals.")

    def _fail(self, code):
        if self.error is None:
            self.error = code
            self.failed(code)

    def begin(self):
        if not self.enabled:
            return False
        self.before = deepcopy(self.window.report())
        if (type(self.before.get("parameter_count")) is not int
                or type(self.before.get("part_count")) is not int):
            self._fail("production_motion_catalogue_missing")
            return True
        self._request("natural")
        return True

    def _request(self, operation):
        self.operation, self.phase = operation, operation + "_start"
        self.handle = None
        self.request_frame = self.window.report().get("frames", 0)
        try:
            request = self.window.start_motion("Diagnostic", 0, track="action", loop=False, weight=1.)
        except (ValueError, RuntimeError):
            self._fail("production_motion_start_rejected")
            return
        if type(request) is not str or not request:
            self._fail("production_motion_start_rejected")

    def started(self, handle):
        if not self.active():
            self.retired_events += 1
            return
        if (self.phase not in ("natural_start", "cancel_start")
                or type(handle) is not MotionHandle or handle._owner is None
                or handle.model_session != self.model_session or handle.track != "action"
                or self.handles and handle.generation <= self.handles[-1].generation):
            self._fail("production_motion_handle_invalid")
            return
        self.handle = handle
        self.handles.append(handle)
        self.phase = self.operation
        if self.operation == "cancel" and self._owned_events(handle):
            self._request_cancel()

    def _owned_events(self, handle):
        return [(batch, event) for batch in self.batches for event in batch["events"]
            if event["track"] == handle.track and event["generation"] == handle.generation]

    def events(self, payload):
        if not self.active():
            self.retired_events += 1
            return
        try:
            value = animation_batch(payload)
            if (value["model_session"] != self.model_session
                    or value["sequence"] != self.sequence + 1
                    or value["frame_generation"] <= self.frame_generation
                    or len(self.batches) >= 512):
                raise ValueError("Invalid painted delivery sequence")
        except (ValueError, TypeError):
            self._fail("production_motion_event_invalid")
            return
        self.sequence, self.frame_generation = value["sequence"], value["frame_generation"]
        self.batches.append(value)
        if self.handle is None:
            return
        owned = self._owned_events(self.handle)
        if self.phase == "cancel" and any(event["kind"] == "began" for _, event in owned):
            self._request_cancel()
        elif self.phase in ("cancel_wait", "done") and any(event["kind"] in ("user", "finished")
                for batch, event in owned if batch["sequence"] > self.cancel_sequence):
            self._fail("production_motion_event_after_cancel")

    def _request_cancel(self):
        owned = self._owned_events(self.handle)
        if (not any(event["kind"] == "began" for _, event in owned)
                or any(event["kind"] == "finished" or event["value"] == _DIAGNOSTIC_USERS[1]
                    for _, event in owned)):
            self._fail("production_motion_cancel_too_late")
            return
        self.phase = "cancel_ack"
        if self.window.cancel_motion(self.handle, fade_out=0.) is not True:
            self._fail("production_motion_cancel_rejected")

    def cancelled(self, handle):
        if not self.active():
            self.retired_events += 1
            return
        if (self.phase != "cancel_ack" or type(handle) is not MotionHandle
                or handle != self.handle or handle._owner is not self.handle._owner):
            self._fail("production_motion_cancel_handle_invalid")
            return
        if any(event["kind"] == "finished" or event["value"] == _DIAGNOSTIC_USERS[1]
                for _, event in self._owned_events(handle)):
            self._fail("production_motion_cancel_too_late")
            return
        self.cancel_sequence, self.cancelled_at = self.sequence, self.clock()
        self.cancel_evaluation = self.window.report().get("authored_evaluations", 0)
        self.cancel_last_evaluation_at = None
        self.phase = "cancel_wait"

    def poll(self, report):
        if self.error or self.phase in ("idle", "done"):
            return self.phase == "done"
        if (report.get("parameter_count") != self.before["parameter_count"]
                or report.get("part_count") != self.before["part_count"]
                or report.get("motion_callback_error_count") != 0):
            self._fail("production_motion_native_catalogue_changed")
            return False
        try:
            sample = virtual_state_sample(report.get("virtual_state_sample"))
        except ValueError:
            self._fail("production_motion_virtual_sample_invalid")
            return False
        if (report.get("virtual_parameter_count", 0) >= 2
                and report.get("virtual_part_count") == 0
                and all(math.isclose(sample["parameters"].get(name, float("nan")), value,
                    rel_tol=1e-7, abs_tol=1e-7) for name, value in _DIAGNOSTIC_VIRTUAL.items())
                and not sample["parts"]):
            self.virtual_sample = deepcopy(sample)
        if self.handle is None:
            return False
        owned = self._owned_events(self.handle)
        presented = (bool(owned) and report.get("frames", 0) > self.request_frame
            and report.get("authored_evaluations", 0) >= max(batch["frame_generation"] for batch, _ in owned)
            and report.get("motion_event_count", 0) >= len(owned))
        if self.phase == "natural":
            kinds = [event["kind"] for _, event in owned]
            if "finished" in kinds:
                if (kinds != ["began", "user", "user", "finished"]
                        or any(left[1]["time"] > right[1]["time"]
                            for left, right in zip(owned, owned[1:]))
                        or [event["value"] for _, event in owned if event["kind"] == "user"]
                            != list(_DIAGNOSTIC_USERS)
                        or owned[-1][1]["reason"] != "natural"):
                    self._fail("production_motion_natural_events_invalid")
                    return False
                if presented and self.virtual_sample is not None:
                    self.natural = {"handle": motion_handle_to_wire(self.handle),
                        "events": [deepcopy(event) for _, event in owned],
                        "painted_batches": [deepcopy(batch) for batch in self.batches
                            if any(event["track"] == self.handle.track
                                and event["generation"] == self.handle.generation
                                for event in batch["events"])],
                        "virtual_state_sample": self.virtual_sample,
                        "parameter_count": report["parameter_count"], "part_count": report["part_count"],
                        "presented_authored_evaluations": report["authored_evaluations"],
                        "presented_frames": report["frames"]}
                    self._request("cancel")
        elif self.phase == "cancel_wait":
            if report.get("authored_evaluations", 0) > self.cancel_evaluation:
                self.cancel_evaluation = report["authored_evaluations"]
                self.cancel_last_evaluation_at = self.clock()
            if (self.clock() - self.cancelled_at < .55 or not presented
                    or self.cancel_last_evaluation_at is None
                    or self.cancel_last_evaluation_at - self.cancelled_at < .5):
                return False
            if [event["kind"] for _, event in owned].count("began") != 1:
                self._fail("production_motion_cancel_began_missing")
                return False
            self.summary = {"model_session": self.model_session, "natural": self.natural,
                "cancelled_handle": motion_handle_to_wire(self.handle),
                "cancel_acknowledged": True, "future_events_suppressed": True,
                "cancel_events_before_ack": [deepcopy(event) for batch, event in owned
                    if batch["sequence"] <= self.cancel_sequence],
                "event_count": report["motion_event_count"],
                "callback_error_count": report["motion_callback_error_count"],
                "last_painted_generation": self.frame_generation,
                "cancel_observation": {"after_ack_seconds": self.clock() - self.cancelled_at,
                    "authored_evaluations": report["authored_evaluations"],
                    "frames": report["frames"]}}
            self.phase = "done"
            return True
        return False


class _FixturePcmPlayer(QObject):
    """Deterministic frame reports; no sink, microphone, PCM bytes or device."""

    position_changed = Signal(object, float)
    finished = Signal(object)

    def __init__(self):
        super().__init__()
        self.clock = PlaybackClock()

    def begin(self, segment):
        identity = self.clock.begin("production-fixture", "fixture-speech", segment,
            sample_rate=16000, voice_frames=16000,
            pause_before_ms=200, pause_after_ms=200)
        self.clock.generation_ended(identity)
        return identity

    def consume(self, identity, frames, *, drained=False):
        if not self.clock.advance(identity, frames, drained=drained):
            return False
        self.position_changed.emit(identity, self.clock.voice_position_seconds)
        result = self.clock.acknowledge(identity)
        if result is not None:
            self.finished.emit(result)
        return result

    def cancel(self, *, muted=False):
        result = self.clock.invalidate("muted" if muted else "cancelled", muted=muted)
        if result is not None:
            self.finished.emit(result)
        return result


def _local_path(value, *, screenshot=False):
    from .crash_fixture import _repository
    raw = Path(value)
    path = Path(os.path.abspath(raw))
    if (".." in raw.parts or not path.is_relative_to(_repository() / ".local")
            or path.resolve() != path or (screenshot and path.suffix.lower() != ".png")):
        raise ValueError("Production probe storage must remain inside repository .local.")
    if screenshot and path.exists():
        raise ValueError("Choose a new production probe screenshot.")
    return path


def _expression_catalogue(window):
    names = window.get_expressions()
    count = window.report().get("expression_count")
    if (not isinstance(names, (tuple, list)) or len(names) > 64
            or any(type(name) is not str or not name or "\x00" in name
                or len(name.encode("utf-8")) > 256 for name in names)
            or len(set(names)) != len(names)
            or type(count) is not int or count != len(names)):
        raise ValueError("The production expression catalogue is incomplete.")
    return tuple(names)


def _evidence(window, generation):
    report = window.report()
    if (report.get("renderer_backend") != "native-core"
            or report.get("error_type") or report.get("resource_cleanup_error_type")
            or report.get("frames", 0) <= 0):
        raise ValueError("The production renderer has no clean native Core frame.")
    keys = ("frames", "total_frames", "unique_rendered_frames", "render_elapsed_seconds",
        "unique_rendered_fps", "renderer_backend", "core_version",
        "authored_evaluations", "rest_pose_evaluations", "parameter_count", "drawable_count",
        "prepared_body_parameter_count", "expression_count", "geometry",
        "device_pixel_ratio", "alpha_samples", "bank_loaded", "comic_events",
        "native_framing", "expression_state",
        "part_count", "motion_groups", "motion_event_count", "motion_callback_error_count",
        "virtual_parameter_count", "virtual_part_count", "virtual_state_sample",
        "playback_event_count", "playback_sample", "full_animation_parity",
        "device_playback_coupled", "multi_monitor_dpi_verified")
    return {"generation": generation, "expression_names": list(_expression_catalogue(window)),
        **{name: deepcopy(report[name]) for name in keys if name in report}}


def _save_screenshot(window, output):
    from .physics import _pin_cache
    image = window.grabFramebuffer()
    if image.isNull() or image.width() > 512 or image.height() > 768:
        raise ValueError("Invalid production screenshot dimensions.")
    buffer = QBuffer()
    buffer.setData(QByteArray())
    if not buffer.open(QIODevice.OpenModeFlag.WriteOnly):
        raise ValueError("Production screenshot buffer failed.")
    try:
        if not image.save(buffer, "PNG"):
            raise ValueError("Production screenshot encoding failed.")
        data = bytes(buffer.data())
    finally:
        buffer.close()
    if not 0 < len(data) <= 2 * 1024 * 1024:
        raise ValueError("Production screenshot exceeds its bound.")
    with _pin_cache(output.parent, create=True):
        # Exclusive creation rejects files introduced since initial admission;
        # pinned ancestry prevents a Windows path redirection during publication.
        with output.open("xb") as destination:
            destination.write(data)


def run_production_probe(app, paths, selected_path, renderer_selection, *,
                         switch_models=(), timeout=90.0, screenshot=None):
    """Exercise the real session with explicit assets and fixture clock events.

    Return ``valid`` only after admitted expressions reach acknowledged,
    evaluated and painted frames, controls, cancellation, optional switches,
    controlled context recovery and graceful owner cleanup succeed. Sampled
    parameter values retain later authored-bank composition; they do not prove
    complete visual parity.
    This entrypoint never opens an audio device or contacts an AI provider.
    """
    if (type(timeout) not in (int, float) or not math.isfinite(timeout)
            or not 5 <= timeout <= 300):
        raise ValueError("Production probe timeout must be between 5 and 300 seconds.")
    if not isinstance(switch_models, (tuple, list)) or len(switch_models) > 8:
        raise ValueError("Choose at most eight explicit model replacements.")
    selection = admit_selection(renderer_selection)
    if selection["backend"] != "native-core":
        raise ValueError("The production probe requires explicit Native Core artifacts.")
    root = _local_path(paths.root)
    output = None if screenshot is None else _local_path(screenshot, screenshot=True)
    model_paths = (selected_path, *switch_models)
    if any(not isinstance(path, (str, Path)) or not str(path) for path in model_paths):
        raise ValueError("Explicit selected model paths are required.")
    app.setQuitOnLastWindowClosed(False)
    session = AvatarSession(root / "cache/avatar-prepared",
        renderer_selection=selection, renderer_settings=root)
    player = _FixturePcmPlayer()
    relay = AvatarPlaybackRelay(player)
    timer = QTimer()
    timer.setInterval(25)
    result = {"valid": False, "selections": [], "controls": [], "playback": [],
        "expression_checks": [], "expressions_verified": False,
        "expression_catalogue_preserved": False,
        "motion_checks": [], "motion_stale_handles": [],
        "diagnostic_motion_selected": False, "motion_commands_verified": False,
        "motion_events_verified": False, "virtual_parameters_verified": False,
        "retired_motion_events_ignored": 0,
        "consumed_pcm_fixture": True, "physical_audio_verified": False,
        "device_playback_coupled": False, "model_switching_verified": False,
        "controlled_context_recovery_verified": False,
        "driver_reset_verified": False, "physical_suspend_resume_verified": False,
        "full_animation_parity": False, "migration_complete": False,
        "owned_workers_stopped": False}
    state = {"phase": "baseline", "started": time.monotonic(), "finished": False,
        "selection": 0, "active_generation": None, "window": None,
        "old": None, "before_frame": 0, "options": None, "configured": None,
        "acked": 0, "expected_ack": 0, "token": None, "stale_event": None}
    windows, motion_checks, stale_motion_handles = [], {}, []

    def finish(code=None):
        if state["finished"]:
            return
        state["finished"] = True
        if code:
            result["error_code"] = code
            result["failed_phase"] = state["phase"]
            failure_windows = windows[-2:]
            active = session.window
            if active is not None and active not in failure_windows:
                failure_windows = [*failure_windows, active]
            keys = ("error_type", "resource_cleanup_error_type", "renderer_backend",
                "frames", "total_frames", "unique_rendered_frames", "authored_evaluations",
                "rest_pose_evaluations", "parameter_count", "part_count",
                "motion_event_count", "motion_callback_error_count", "virtual_parameter_count",
                "virtual_part_count", "virtual_state_sample", "playback_event_count",
                "playback_sample", "expression_count", "expression_state", "native_framing")
            result["failure_reports"] = []
            for window in failure_windows:
                try:
                    report = window.report()
                    value = {name: deepcopy(report[name]) for name in keys if name in report}
                    checker = motion_checks.get(window)
                    if checker is not None:
                        value["model_session"] = checker.model_session
                        value["diagnostic_motion_phase"] = checker.phase
                    result["failure_reports"].append(value)
                except (ValueError, TypeError, RuntimeError):
                    result["failure_reports"].append({"error_type": "failure_report_unavailable"})
        relay.close()
        session.close()
        app.quit()

    def ready(generation):
        try:
            window = session.window
            if window is None:
                raise ValueError("Missing activated renderer")
            state["active_generation"] = generation
            relay.attach_avatar(window, model_session=generation)
            window.playback_applied.connect(
                lambda sequence, owner=window: playback_ack(owner, sequence))
            window.overlay_configured.connect(
                lambda options, owner=window: configured(owner, options))
            window.expression_applied.connect(
                lambda name, owner=window: expression_ack(owner, name))
            motion_checks[window] = _DiagnosticMotionCheck(window, generation,
                active=lambda owner=window, expected=generation: session.window is owner
                    and state["active_generation"] == expected and owner.isVisible(),
                failed=finish)
            result["diagnostic_motion_selected"] = (result["diagnostic_motion_selected"]
                or motion_checks[window].enabled)
            if window not in windows:
                windows.append(window)
        except Exception:
            finish("production_attachment_failed")

    def playback_ack(owner, sequence):
        if owner is session.window:
            state["acked"] = max(state["acked"], sequence)

    def configured(owner, options):
        if owner is session.window:
            state["configured"] = deepcopy(options)

    def expression_ack(owner, name):
        if owner is session.window:
            state["expression_ack"] = name

    def after_expressions(window):
        following = state["after_expressions"]
        checker = motion_checks[window]
        if checker.enabled:
            state.update(phase="motion", after_motion=following)
            checker.begin()
            return
        after_motion(window, following)

    def after_motion(window, following):
        if following == "controls":
            issue_config(window, {"show_wings": False, "body_mode": "half"}, "half")
        elif following == "switch":
            start_switch(window)
        else:
            if output is not None:
                try:
                    _save_screenshot(window, output)
                except (ValueError, OSError):
                    finish("production_screenshot_failed")
                    return
                result["screenshot"] = str(output)
            finish()

    def reject_retired_motion_handles(window):
        if not stale_motion_handles:
            return True
        rejected = []
        for handle in stale_motion_handles:
            if handle.model_session == session.generation or window.cancel_motion(handle) is not False:
                finish("production_motion_stale_handle_accepted")
                return False
            rejected.append(motion_handle_to_wire(handle))
        if window.render_ready is not True:
            finish("production_motion_stale_handle_retired_current")
            return False
        result["motion_stale_handles"].append({"model_session": session.generation,
            "rejected_handles": rejected})
        return True

    def issue_expression(window):
        report = window.report()
        name = state["expression_names"][state["expression_index"]]
        state.update(phase="expression", expression_ack=None,
            before_frame=report["frames"],
            before_evaluation=report.get("authored_evaluations", 0))
        try:
            accepted = window.set_expression(name)
        except (ValueError, RuntimeError):
            finish("production_expression_rejected")
            return
        if accepted is False:
            finish("production_expression_rejected")

    def start_expressions(window, following):
        names = _expression_catalogue(window)
        unavailable = "__amika_production_unregistered__"
        while unavailable in names:
            unavailable += "_"
        try:
            window.set_expression(unavailable)
        except ValueError:
            pass
        else:
            finish("production_unknown_expression_accepted")
            return
        state.update(expression_names=names, expression_index=0,
            after_expressions=following)
        if names:
            issue_expression(window)
        else:
            after_expressions(window)

    def expression_ready(window, report):
        name = state["expression_names"][state["expression_index"]]
        clearing = expression_selection(name) is None
        acknowledged_name = "neutral" if clearing else name
        composed = report.get("expression_state")
        if (state["expression_ack"] != acknowledged_name
                or report["frames"] <= state["before_frame"]
                or report.get("authored_evaluations", 0) <= state["before_evaluation"]
                or not isinstance(composed, dict) or composed.get("name") != acknowledged_name
                or (clearing and (composed.get("cleared") is not True
                                  or composed.get("controller_owned") is not False))
                or (not clearing and composed.get("controller_owned") is not True)
                or composed.get("presented") is not True
                or type(composed.get("evaluated_generation")) is not int
                or composed["evaluated_generation"] <= 0
                or type(composed.get("authored_evaluations")) is not int
                or composed.get("authored_evaluations", 0) <= state["before_evaluation"]
                or type(composed.get("elapsed_seconds")) not in (int, float)
                or type(composed.get("fade_in_seconds")) not in (int, float)
                or not math.isfinite(composed["elapsed_seconds"])
                or not math.isfinite(composed["fade_in_seconds"])
                or not 0 <= composed["fade_in_seconds"] <= composed["elapsed_seconds"]):
            return False
        result["expression_checks"].append({"generation": session.generation,
            "name": name, "acknowledged": True, "renderer_frames": report["frames"],
            "operation": "clear" if clearing else "start",
            "controller_state": deepcopy(composed), "full_visual_parity": False})
        return True

    def relay_failed(code):
        window = session.window
        if window is not None and relay.model_session == state["active_generation"]:
            window.retire_playback(code)
        finish(code)

    def issue_config(window, options, next_phase):
        report = window.report()
        state.update(options=options, configured=None, before_frame=report["frames"],
            before_evaluation=report.get("authored_evaluations", 0), phase=next_phase)
        if not window.configure_overlay(**options):
            finish("production_control_rejected")

    def issue_playback(window, frames=None, *, drained=False, begin=None, cancel=False,
                       next_phase):
        report = window.report()
        state.update(before_frame=report["frames"],
            before_evaluation=report.get("authored_evaluations", 0), phase=next_phase)
        if begin is not None:
            token = player.begin(begin)
            state["token"] = token
            if not relay.begin(token, deepcopy(_CUE)):
                finish("production_playback_rejected")
                return
            if state["stale_event"] is None:
                from .playback_events import playback_event, event_to_wire
                state["stale_event"] = event_to_wire(playback_event("begin", player.clock,
                    token, model_session=state["active_generation"], sequence=1, cue=_CUE))
        elif cancel:
            if player.cancel(muted=True) is None:
                finish("production_cancel_failed")
                return
        else:
            outcome = player.consume(state["token"], frames, drained=drained)
            if drained and (outcome is None or outcome.played is not True):
                finish("production_fixture_drain_failed")
                return
            if not drained and outcome is not None:
                finish("production_fixture_early_ack")
                return
        # The relay's sequence is private implementation state; ACK evidence is
        # observed against the public event count in the normal child report.
        state["expected_ack"] = state["acked"] + (2 if drained else 1)

    def sample_ready(window, *, speaking, mouth):
        if state["acked"] < state["expected_ack"]:
            return False
        report = window.report()
        if (report.get("frames", 0) <= state["before_frame"]
                or report.get("authored_evaluations", 0) <= state["before_evaluation"]):
            return False
        # Completed/cancelled bindings clear their voice position. The audio
        # clock retains its final counters for evidence after ownership ends.
        expected_voice = (player.clock.voice_position_seconds
            if player.clock.identity is not None else 0.)
        sample = report.get("playback_sample")
        if (not isinstance(sample, dict) or sample.get("speaking") is not speaking
                or type(sample.get("mouth_level")) not in (float, int)
                or type(sample.get("voice_position")) not in (float, int)
                or not math.isclose(sample["voice_position"],
                    expected_voice, rel_tol=1e-7, abs_tol=1e-7)):
            return False
        if not math.isclose(sample["mouth_level"], .7 if mouth else 0.,
                rel_tol=1e-7, abs_tol=1e-7):
            return False
        result["playback"].append({"phase": state["phase"],
            "acknowledged_sequence": state["acked"],
            "processed_frames": player.clock.processed_frames,
            "voice_position": player.clock.voice_position_seconds,
            "sample": deepcopy(sample), "renderer_frames": report["frames"],
            "comic_events": report.get("comic_events", 0)})
        return True

    def start_switch(window):
        if state["selection"] + 1 < len(model_paths):
            state.update(phase="switching", old=window,
                before_generation=state["active_generation"])
            state["selection"] += 1
            session.load(model_paths[state["selection"]])
        else:
            state.update(phase="recovering", old=window,
                before_generation=state["active_generation"],
                geometry=deepcopy(window.report().get("geometry")))
            if not window.probe_context_loss():
                finish("production_context_rejected")

    def tick():
        if state["finished"]:
            return
        try:
            if time.monotonic() - state["started"] >= timeout:
                result["timeout_phase"] = state["phase"]
                finish("production_timeout")
                return
            window = session.window
            if (window is None or not window.isVisible()
                    or state["active_generation"] != session.generation):
                return
            report = window.report()
            if report.get("error_type") or report.get("resource_cleanup_error_type"):
                finish("production_renderer_failed")
                return
            if report.get("frames", 0) < 16:
                return
            phase = state["phase"]
            if phase == "baseline":
                result["selections"].append(_evidence(window, session.generation))
                start_expressions(window, "controls")
            elif phase == "motion":
                checker = motion_checks[window]
                if checker.poll(report):
                    result["motion_checks"].append(deepcopy(checker.summary))
                    stale_motion_handles.extend(checker.handles)
                    after_motion(window, state["after_motion"])
            elif phase == "expression" and expression_ready(window, report):
                state["expression_index"] += 1
                if state["expression_index"] < len(state["expression_names"]):
                    issue_expression(window)
                else:
                    after_expressions(window)
            elif phase in ("half", "full"):
                if (state["configured"] != state["options"]
                        or report["frames"] <= state["before_frame"]
                        or report.get("authored_evaluations", 0) <= state["before_evaluation"]):
                    return
                framing = report.get("native_framing")
                if (not isinstance(framing, dict) or any(
                        framing.get(key) != value for key, value in state["options"].items())):
                    return
                result["controls"].append({"options": state["configured"],
                    "renderer_frames": report["frames"], "native_framing": deepcopy(framing)})
                if phase == "half":
                    issue_config(window, {"show_wings": True, "body_mode": "full"}, "full")
                else:
                    issue_playback(window, begin="played", next_phase="pending")
            elif phase == "pending" and sample_ready(window, speaking=False, mouth=False):
                issue_playback(window, 1600, next_phase="before_pause")
            elif phase == "before_pause" and sample_ready(window, speaking=False, mouth=False):
                issue_playback(window, 7200, next_phase="voice")
            elif phase == "voice" and sample_ready(window, speaking=True, mouth=True):
                issue_playback(window, 19200, next_phase="after_pause")
            elif phase == "after_pause" and sample_ready(window, speaking=False, mouth=False):
                issue_playback(window, 22400, next_phase="undrained")
            elif phase == "undrained" and sample_ready(window, speaking=False, mouth=False):
                issue_playback(window, 22400, drained=True, next_phase="drained")
            elif phase == "drained" and sample_ready(window, speaking=False, mouth=False):
                issue_playback(window, begin="cancelled", next_phase="cancel_pending")
            elif phase == "cancel_pending" and sample_ready(window, speaking=False, mouth=False):
                issue_playback(window, 7200, next_phase="cancel_voice")
            elif phase == "cancel_voice" and sample_ready(window, speaking=True, mouth=True):
                issue_playback(window, cancel=True, next_phase="muted")
            elif phase == "muted" and sample_ready(window, speaking=False, mouth=False):
                result["playback_event_count"] = report.get("playback_event_count", 0)
                start_switch(window)
            elif phase == "switching":
                old = state["old"]
                if (window is old or session.generation <= state["before_generation"]
                        or not old.process.stopped):
                    return
                value = _evidence(window, session.generation)
                value["previous_shutdown"] = deepcopy(old.shutdown_flags)
                value["stale_model_event_rejected"] = (
                    window.send_playback_event(deepcopy(state["stale_event"])) is False)
                if not value["stale_model_event_rejected"] or window.render_ready is not True:
                    finish("production_stale_model_failed")
                    return
                result["selections"].append(value)
                if not reject_retired_motion_handles(window):
                    return
                start_expressions(window, "switch")
            elif phase == "recovering":
                old = state["old"]
                if (window is old or session.generation <= state["before_generation"]
                        or not old.process.stopped):
                    return
                if report.get("geometry") != state["geometry"]:
                    finish("production_recovery_geometry_changed")
                    return
                result["recovered"] = _evidence(window, session.generation)
                result["expression_catalogue_preserved"] = (
                    result["recovered"]["expression_names"]
                    == result["selections"][-1]["expression_names"])
                if not result["expression_catalogue_preserved"]:
                    finish("production_expression_catalogue_changed")
                    return
                result["context_shutdown"] = deepcopy(old.shutdown_flags)
                if not reject_retired_motion_handles(window):
                    return
                start_expressions(window, "finish")
        except Exception:
            result["failed_phase"] = state["phase"]
            finish("production_probe_failed")

    session.ready.connect(ready)
    session.failed.connect(lambda generation, code: finish(code))
    relay.failed.connect(relay_failed)
    timer.timeout.connect(tick)
    try:
        session.load(selected_path)
        timer.start()
        if not state["finished"]:
            app.exec()
    except Exception:
        finish("production_probe_failed")
    finally:
        timer.stop()
        relay.close()
        session.close()
        result["owned_workers_stopped"] = session.shutdown(timeout=8.0)
        result["lifecycle"] = session.lifecycle_report()
        result["native_cleanup_errors"] = list(session.native_cleanup_errors)
        result["shutdowns"] = [deepcopy(window.shutdown_flags) for window in windows]
        result["retired_motion_events_ignored"] = sum(checker.retired_events
            for checker in motion_checks.values())
        cache = root / "cache/avatar-prepared"
        result["owned_snapshots_remaining"] = len(list(cache.glob("amika-avatar-*")))
    closed = (bool(windows) and all(all(proof.get(key) is True for key in CLOSE_KEYS)
        and not proof.get("cleanup_error_type") for proof in result["shutdowns"]))
    good = (not result.get("error_code") and result["owned_workers_stopped"]
        and not result["native_cleanup_errors"] and closed
        and result["owned_snapshots_remaining"] == 0
        and len(result["selections"]) == len(model_paths)
        and len(result["controls"]) == 2 and len(result["playback"]) == 9
        and result["expression_catalogue_preserved"]
        and len(result["expression_checks"]) == sum(len(value["expression_names"])
            for value in (*result["selections"], result.get("recovered", {"expression_names": []})))
        and result.get("playback_event_count", 0) >= 10
        and (not result["diagnostic_motion_selected"] or all(
            checker.phase == "done" for checker in motion_checks.values() if checker.enabled))
        and (selection["bank_directory"] is None or all(
            value.get("bank_loaded") is True for value in
            (*result["selections"], result.get("recovered", {})))))
    result["model_switching_verified"] = good and len(model_paths) > 1
    result["controlled_context_recovery_verified"] = (good
        and result["lifecycle"]["automatic_recovery_succeeded"] == 1)
    result["expressions_verified"] = good and bool(result["expression_checks"])
    result["motion_commands_verified"] = good and bool(result["motion_checks"])
    result["motion_events_verified"] = result["motion_commands_verified"]
    result["virtual_parameters_verified"] = result["motion_commands_verified"]
    result["valid"] = good and result["controlled_context_recovery_verified"]
    return result
