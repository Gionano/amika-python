"""Deterministic model-switch ownership checks; these do not render native models."""

import os
import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace
import threading

import pytest
from PySide6.QtWidgets import QApplication
from PySide6.QtGui import QCloseEvent

from amika.avatar import overlay as implementation
from amika.avatar.model import ModelDescriptor, ModelValidationError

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
            self.native = SimpleNamespace(HasMocConsistencyFromFile=check)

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


def test_successful_switch_retires_old_resources_on_current_context(switching):
    case = switching
    assert case.window.switch_model(case.path) == 1
    assert case.window.model is case.candidate
    assert case.window.descriptor.path == case.path
    assert case.window.pose == {}
    assert case.window.frame_count == 0
    assert case.window.total_frame_count == 42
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
