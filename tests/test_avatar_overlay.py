"""Deterministic model-switch and playback checks with fixture models."""

from dataclasses import replace
import os
import importlib.util
import json
import math
from pathlib import Path
from types import SimpleNamespace
import threading

import pytest
from PySide6.QtWidgets import QApplication
from PySide6.QtGui import QCloseEvent, QSurfaceFormat

from amika.audio.clock import PlaybackClock
from amika.avatar import compatibility_renderer
from amika.avatar import overlay as implementation
from amika.avatar.binding import Parameter
from amika.avatar.model import ModelDescriptor, ModelValidationError
from amika.avatar.playback_events import playback_event

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


@pytest.fixture(scope="module")
def qt_application():
    return QApplication.instance() or QApplication(["amika-avatar-tests"])


@pytest.fixture
def switching(tmp_path, qt_application, monkeypatch):
    moc = tmp_path / "fixture.moc3"
    moc.write_bytes(b"MOC3fixture")

    def validate(path):
        return ModelDescriptor(Path(path), (moc,), (), (), (), ())

    monkeypatch.setattr(implementation, "validate_model", validate)
    window = implementation.AvatarOverlay(tmp_path / "old.model3.json")
    events = []
    context = SimpleNamespace(isValid=lambda: True)
    monkeypatch.setattr(window, "makeCurrent", lambda: events.append("make-current"))
    monkeypatch.setattr(window, "doneCurrent", lambda: events.append("done-current"))
    monkeypatch.setattr(window, "context", lambda: context)
    monkeypatch.setattr(window, "update", lambda: events.append("request-frame"))
    monkeypatch.setattr(implementation.QOpenGLContext, "currentContext", lambda: context)
    def check(path):
        events.append("consistency")
        return True

    class Model:
        def __init__(self, name):
            self.name = name
            self.descriptor = validate(tmp_path / f"{name}.model3.json")
            self.parameters = {}
            self.native = SimpleNamespace(HasMocConsistencyFromFile=check, GetMotionGroups=lambda: {})

        def resize(self, width, height):
            events.append(f"resize-{self.name}")

        def close(self):
            events.append(f"close-{self.name}")

    old, candidate = Model("old"), Model("candidate")

    def load(descriptor, module):
        events.append("load-candidate")
        return candidate

    monkeypatch.setattr(implementation, "CubismModel", load)
    window.model = old
    window.module = object()  # No global SDK init/dispose is permitted during a switch.
    window._owns_sdk = True
    window.pose = {"OldModelOnlyParameter": 0.5}
    window.frame_count = window.total_frame_count = 42
    window._samples = [{"frame": 30}]
    window._timer.start()
    yield SimpleNamespace(window=window, old=old, candidate=candidate, events=events,
                          path=tmp_path / "new.model3.json", moc=moc, context=context)
    window._timer.stop()
    window._owns_sdk = False
    window.model = None
    window.close()


def test_overlay_requests_compatibility_functions_for_cubism(switching):
    surface = switching.window.format()
    assert surface.profile() == QSurfaceFormat.OpenGLContextProfile.CompatibilityProfile
    assert surface.testOption(QSurfaceFormat.FormatOption.DeprecatedFunctions)


@pytest.mark.parametrize(("emotion", "expression", "manual", "muted"), (
    ("senang", "bright-smile", None, False),
    ("marah", "furrowed-brows", None, True),
    ("senang", "bright-smile", "wink", False),
    ("sayang", None, "wink", False),
))
def test_compatibility_face_and_lip_sync_follow_consumed_pcm(switching, monkeypatch, emotion, expression, manual, muted):
    window = switching.window
    mouth = "ParamMouthOpenY"
    window.descriptor = replace(window.descriptor, lip_parameters=(mouth, "MissingMouth"))
    window.model.parameters = {mouth: Parameter(0, -1., .75, .25)}
    window._motion, window._playback = window._prepare_playback(window.model, None, 1)
    window.pose[mouth] = .4
    poses = []
    expressions = []
    window.model.native.GetExpressions = lambda: ["bright-smile", "furrowed-brows", "wink"]
    window.model.native.SetExpression = expressions.append
    window.model.native.ResetExpression = lambda: expressions.append(None)
    if manual is not None:
        window.set_expression(manual)
    before_speech = [manual] if manual else []
    window.model.native.GetParamValueById = lambda name: poses[-1][name]

    def advance(_delta, pose, *, before_physics):
        poses.append(pose)
        before_physics(window.model)

    window.model.advance = advance
    window.module = SimpleNamespace(clearBuffer=lambda *_args: None)
    monkeypatch.setattr(compatibility_renderer, "glBindFramebuffer", lambda *_args: None)
    monkeypatch.setattr(compatibility_renderer, "glViewport", lambda *_args: None)
    now = window._started
    monkeypatch.setattr(implementation.time, "perf_counter", lambda: now)

    def paint_mouth():
        nonlocal now
        now += .02
        window.paintGL()
        assert window.render_error is None
        assert "MissingMouth" not in poses[-1]
        return poses[-1][mouth]

    clock = PlaybackClock()
    identity = clock.begin("turn", "speech", "segment", sample_rate=1000,
                           voice_frames=1000, pause_before_ms=200, pause_after_ms=200)
    cue = {"emotion": emotion, "stage": "surface", "partId": "one", "register": "warm",
           "rhythm": {"step": .02, "envelope": [.8] * 50, "events": []}}

    def deliver(operation, sequence, *, session=1, **kwargs):
        event = playback_event(operation, clock, identity, model_session=session, sequence=sequence, **kwargs)
        return window.handle_playback_event(event)

    assert paint_mouth() == .4
    assert deliver("begin", 1, cue=cue)
    assert paint_mouth() == .25
    assert clock.advance(identity, 200)
    assert deliver("position", 2)
    assert paint_mouth() == .25
    assert clock.advance(identity, 450)
    assert not deliver("position", 3, session=2)
    assert paint_mouth() == .25
    assert expressions == before_speech
    assert window._motion.speech.cues == ()
    assert deliver("position", 3)
    assert paint_mouth() == pytest.approx(.25 + .4 * (1 - math.exp(-14 * .02)))
    eased = paint_mouth()
    assert eased == pytest.approx(.25 + .4 * (1 - math.exp(-14 * .04)))
    assert expressions == before_speech + ([expression] if expression else [])
    assert window._playback_sample.voice_position == .25
    assert window._playback_sample.speaking
    assert window._motion.speech.cues[0]["emotion"] == emotion

    if muted:
        result = clock.invalidate("muted", muted=True)
    else:
        assert clock.generation_ended(identity)
        assert clock.advance(identity, clock.total_frames, drained=True)
        result = clock.acknowledge(identity)
    assert deliver("finish", 4, result=result)
    if muted:
        assert paint_mouth() == .4
    else:
        assert .25 < paint_mouth() < eased
        for _ in range(30):
            settled = paint_mouth()
        assert settled == .4
    assert window._motion.speech.cues == ()
    assert window._playback_sample.mouth_level == 0.
    assert not window._playback_sample.speaking
    assert window._playback_event_count == 4
    assert expressions == before_speech + ([expression, manual] if expression else [])


def test_compatibility_renderer_draws_physical_viewport_with_an_independent_projection(
        switching, monkeypatch):
    cleared = []
    renderer = compatibility_renderer.CompatibilityRenderer(switching.window.descriptor)
    renderer.model = switching.old
    renderer._gl_context = switching.context
    renderer.module = SimpleNamespace(clearBuffer=lambda *color: cleared.append(color))
    renderer.model.resize = lambda *size: switching.events.append(size)
    renderer.model.advance = lambda *_args, **_kwargs: None
    monkeypatch.setattr(compatibility_renderer, "glBindFramebuffer",
                        lambda target, framebuffer: switching.events.append((target, framebuffer)))
    monkeypatch.setattr(compatibility_renderer, "glViewport",
                        lambda *bounds: switching.events.append(bounds))

    assert renderer.draw(1200, 1800, framebuffer=42, projection_size=(690, 1024))
    assert switching.events == [(690, 1024), (compatibility_renderer.GL_FRAMEBUFFER, 42),
                                (0, 0, 1200, 1800)]
    assert cleared == [(0.0, 0.0, 0.0, 0.0)]
    assert renderer.frame_count == 1

    renderer._gl_context = SimpleNamespace(isValid=lambda: True)
    assert not renderer.draw(1200, 1800, framebuffer=42)
    assert renderer.render_error == "context_lost"
    assert renderer.frame_count == 1


def test_successful_switch_retires_old_resources_on_current_context(switching):
    case = switching
    assert case.window.switch_model(case.path) == 1
    assert case.window.model is case.candidate
    assert case.window.descriptor.path == case.path
    assert case.window.pose == {}
    assert case.window.frame_count == 0
    assert case.window.total_frame_count == 42
    assert case.window._playback.model_session == 2
    assert case.window._playback.bridge.speech is case.window._motion.speech
    assert case.window._samples == []
    assert case.window._timer.isActive()
    assert case.events == ["make-current", "consistency", "load-candidate", "resize-candidate",
                           "close-old", "done-current", "request-frame"]


def test_validation_failure_does_not_touch_live_model(switching, monkeypatch):
    def invalid(path):
        raise ModelValidationError("Invalid reference")

    monkeypatch.setattr(implementation, "validate_model", invalid)
    with pytest.raises(ModelValidationError):
        switching.window.switch_model(switching.path)
    assert switching.window.model is switching.old
    assert switching.window.frame_count == 42
    assert switching.window._timer.isActive()
    assert switching.events == []


def test_moc_signature_rejects_known_native_abort_input(switching):
    switching.moc.write_bytes(b"bad")
    with pytest.raises(ModelValidationError, match="MOC3 signature"):
        switching.window.switch_model(switching.path)
    assert switching.window.model is switching.old
    assert switching.events == []


def test_initial_model_rejects_known_native_abort_input(switching):
    switching.moc.write_bytes(b"bad")
    with pytest.raises(ModelValidationError, match="MOC3 signature"):
        implementation.AvatarOverlay(switching.path)


def test_sdk_inconsistent_candidate_preserves_old_model(switching):
    switching.old.native.HasMocConsistencyFromFile = lambda path: False
    with pytest.raises(implementation.ModelSwitchError):
        switching.window.switch_model(switching.path)
    assert switching.window.model is switching.old
    assert switching.window.switch_error == "ModelValidationError"
    assert switching.window.switch_failures == 1
    assert switching.window._timer.isActive()
    assert switching.events == ["make-current", "done-current"]


def test_native_load_exception_preserves_active_pose_and_clock(switching, monkeypatch):
    def fail(descriptor, module):
        raise RuntimeError("Native load failed")

    monkeypatch.setattr(implementation, "CubismModel", fail)
    with pytest.raises(implementation.ModelSwitchError):
        switching.window.switch_model(switching.path)
    assert switching.window.model is switching.old
    assert switching.window.pose == {"OldModelOnlyParameter": 0.5}
    assert switching.window.frame_count == 42
    assert switching.window.model_generation == 0
    assert switching.window.render_error is None
    assert switching.window._timer.isActive()
    assert switching.events == ["make-current", "consistency", "done-current"]


def test_failed_candidate_preparation_releases_only_candidate(switching):
    def fail(width, height):
        raise RuntimeError("Resize failed")

    switching.candidate.resize = fail
    with pytest.raises(implementation.ModelSwitchError):
        switching.window.switch_model(switching.path)
    assert switching.window.model is switching.old
    assert switching.events == ["make-current", "consistency", "load-candidate",
                                "close-candidate", "done-current"]


def test_unavailable_gl_context_does_not_load_candidate(switching):
    switching.context.isValid = lambda: False
    with pytest.raises(implementation.ModelSwitchError):
        switching.window.switch_model(switching.path)
    assert switching.window.model is switching.old
    assert switching.events == ["make-current", "done-current"]


def test_worker_thread_cannot_touch_native_resources(switching):
    failures = []

    def run():
        try:
            switching.window.switch_model(switching.path)
        except Exception as error:
            failures.append(str(error))

    worker = threading.Thread(target=run)
    worker.start()
    worker.join(timeout=2)
    assert not worker.is_alive()
    assert failures == ["Native models must be switched on the GUI thread."]
    assert switching.events == []


def test_old_resource_cleanup_failure_is_reported_separately(switching):
    def fail():
        raise RuntimeError("Retirement failed")

    switching.old.close = fail
    assert switching.window.switch_model(switching.path) == 1
    assert switching.window.model is switching.candidate
    assert switching.window.resource_cleanup_error == "RuntimeError"
    assert not switching.window._timer.isActive()
    assert switching.events[-2:] == ["done-current", "request-frame"]


def test_post_adoption_context_release_failure_stops_frames_and_reports_cleanup(switching, monkeypatch):
    def fail():
        raise RuntimeError("Context release failed")

    monkeypatch.setattr(switching.window, "doneCurrent", fail)
    assert switching.window.switch_model(switching.path) == 1
    assert switching.window.model is switching.candidate
    assert switching.window.resource_cleanup_error == "RuntimeError"
    assert not switching.window._timer.isActive()


def test_final_cleanup_attempts_sdk_disposal_after_gl_release_failure(switching):
    def gl_release():
        switching.events.append("gl-release")
        raise RuntimeError("Release failed")

    switching.window.module = SimpleNamespace(glRelease=gl_release,
        dispose=lambda: switching.events.append("dispose"))
    switching.window.closeEvent(QCloseEvent())
    assert switching.window.resource_cleanup_error == "RuntimeError"
    assert switching.window.model is None
    assert not switching.window._owns_sdk
    assert switching.events == ["make-current", "close-old", "gl-release", "dispose", "done-current"]


@pytest.mark.parametrize("failure", ["grab", "screenshot", "report"])
def test_probe_always_closes_after_snapshot_or_storage_failure(tmp_path, monkeypatch, capsys, failure):
    spec = importlib.util.spec_from_file_location("avatar_probe_under_test",
        Path(__file__).resolve().parents[1] / "scripts" / "probe_live2d.py")
    probe = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(probe)
    timers, events = [], []
    state = {"quit": False}
    callbacks = {}

    class App:
        def __init__(self, argv):
            pass

        def exec(self):
            while timers and not state["quit"]:
                timers.sort(key=lambda item: item[0])
                timers.pop(0)[1]()

        def quit(self):
            events.append("quit")
            state["quit"] = True

    class Overlay:
        resource_cleanup_error = None
        render_error = None
        _owns_sdk = True
        model = SimpleNamespace(native=SimpleNamespace(GetExpressions=lambda: []))

        def __init__(self, *args, **kwargs):
            self.ready = SimpleNamespace(connect=lambda cb: callbacks.update(ready=cb))
            self.failed = SimpleNamespace(connect=lambda cb: callbacks.update(failed=cb))

        def show(self):
            callbacks["ready"]()

        def report(self):
            return {"frames": 2, "error_type": None, "resource_cleanup_error_type": None}

        def grabFramebuffer(self):
            if failure == "grab":
                raise RuntimeError("Framebuffer failed")
            return SimpleNamespace(width=lambda: 8, height=lambda: 8,
                pixelColor=lambda x, y: SimpleNamespace(alpha=lambda: 255), save=lambda path: True)

        def close(self):
            if self._owns_sdk:
                events.append("close")
            self._owns_sdk = False

        def isVisible(self):
            return self._owns_sdk

    class Session:
        generation = 1

        def __init__(self, *args, **kwargs):
            self.window = Overlay()
            self.ready = SimpleNamespace(connect=lambda cb: callbacks.update(ready=cb))
            self.failed = SimpleNamespace(connect=lambda cb: callbacks.update(failed=cb))

        def load(self, path):
            callbacks["ready"](self.generation)

        def close(self):
            self.window.close()

        def shutdown(self, timeout):
            self.close()
            return True

    monkeypatch.setattr(probe, "QApplication", App)
    monkeypatch.setattr(probe, "AvatarSession", Session)
    monkeypatch.setattr(probe, "binding_audit", lambda: {})
    monkeypatch.setattr(probe, "QTimer", SimpleNamespace(
        singleShot=lambda duration, callback: timers.append((duration, callback))))
    blocked = tmp_path / "file-not-directory"
    blocked.write_text("fixture", encoding="utf-8")
    argv = ["probe_live2d.py", "--model", "fixture.model3.json"]
    if failure in ("screenshot", "report"):
        argv += [f"--{failure}", str(blocked / "result")]
    monkeypatch.setattr(probe.sys, "argv", argv)
    assert probe.main() == 1
    assert events == ["close", "quit"]
    result = json.loads(capsys.readouterr().out)
    assert result["shutdown"]["window_closed"]
    assert result["shutdown"]["sdk_owner_released"]
    assert result.get("probe_error_type") or result.get("report_error_type")
    assert not result["same_process_switch_verified"]
