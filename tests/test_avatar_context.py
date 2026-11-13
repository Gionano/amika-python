"""Context-loss admission and disposal fixtures; no native SDK or GPU reset."""

from types import SimpleNamespace

import pytest
from PySide6.QtWidgets import QApplication

from amika.avatar import overlay, render_process
from amika.avatar.model import ModelDescriptor


@pytest.fixture
def window(tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication(["context-fixture"])
    descriptor = ModelDescriptor(tmp_path / "selected.model3.json", (), (), (), (), ())
    value = overlay.AvatarOverlay(descriptor)
    events = []
    context = SimpleNamespace(isValid=lambda: True)
    monkeypatch.setattr(value, "context", lambda: context)
    monkeypatch.setattr(overlay.QOpenGLContext, "currentContext", lambda: context)
    monkeypatch.setattr(value, "makeCurrent", lambda: events.append("current"))
    monkeypatch.setattr(value, "doneCurrent", lambda: events.append("released"))
    value.model = SimpleNamespace(close=lambda: events.append("model-close"))
    value.module = SimpleNamespace(glRelease=lambda: events.append("gl-release"),
                                   dispose=lambda: events.append("sdk-dispose"))
    value._owns_sdk = True
    value._timer.start()
    value.failed.connect(lambda code: events.append(code))
    yield value, events, context, app
    value.model = None
    value._owns_sdk = overlay.AvatarOverlay._active = False
    value.close()


def test_context_destruction_releases_native_resources_before_failure(window):
    value, events, _, _ = window
    value._context_about_to_destroy()
    assert events == ["current", "model-close", "gl-release", "sdk-dispose", "released", "context_lost"]
    assert value.model is None and not value._owns_sdk and not value._timer.isActive()
    assert value.render_error == "context_lost" and value.resource_cleanup_error is None
    value._context_about_to_destroy()
    value.initializeGL()
    assert len(events) == 6  # A destroyed widget cannot initialize another SDK owner.


def test_invalid_context_skips_gl_calls_and_retains_unconfirmed_native_owner(window):
    value, events, context, _ = window
    context.isValid = lambda: False
    model = value.model
    assert not value.check_context(current=True)
    assert events == ["current", "released", "context_lost"]
    assert value.model is model and value._owns_sdk
    assert value.resource_cleanup_error == "ContextUnavailable"
    value.close()
    assert "model-close" not in events and "gl-release" not in events
    assert value._owns_sdk and value.model is model


def test_expected_close_does_not_request_automatic_context_recovery(window):
    value, events, _, _ = window
    value.close()
    value._context_about_to_destroy()
    assert events == ["current", "model-close", "gl-release", "sdk-dispose", "released"]
    assert value.render_error is None and not value._owns_sdk


def test_current_context_mismatch_stops_rendering_before_sdk_use(window, monkeypatch):
    value, events, _, _ = window
    monkeypatch.setattr(overlay.QOpenGLContext, "currentContext", lambda: None)
    assert not value.check_context(current=True)
    assert "model-close" not in events and value._owns_sdk
    assert value.resource_cleanup_error == "ContextUnavailable"


def test_disposal_failure_is_retained_after_context_lost(window):
    value, events, _, _ = window
    def fail():
        events.append("model-close-failed")
        raise RuntimeError("fixture")
    value.model.close = fail
    value._context_about_to_destroy()
    assert events == ["current", "model-close-failed", "gl-release", "sdk-dispose", "released", "context_lost"]
    assert value.resource_cleanup_error == "RuntimeError" and value.render_error == "context_lost"


def test_context_probe_command_and_terminal_error_are_bounded():
    assert render_process._command({"kind": "probe_context_loss", "id": "test"}) == {
        "kind": "probe_context_loss", "id": "test"}
    with pytest.raises(render_process.RenderWireError):
        render_process._command({"kind": "probe_context_loss", "id": "test", "pid": 100})
    assert "context_lost" in render_process.FAILURES
