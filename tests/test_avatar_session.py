"""Window failure/identity fixtures; no native model or GPU is opened."""

import pytest
from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QApplication

from amika.ui.avatar_loader import AvatarSession


class Loader(QObject):
    prepared = Signal(int, object)
    failed = Signal(int, str)

    def __init__(self, root, parent):
        super().__init__(parent)
        self.generation = 0
        self.released = []

    def load(self, path):
        self.generation += 1
        return self.generation

    def release(self, lease):
        self.released.append(lease)

    def cancel(self):
        self.generation += 1

    def shutdown(self, timeout=3.0):
        return True


class Window(QObject):
    ready = Signal()
    failed = Signal(str)
    closed = Signal()
    lease_released = Signal(object)

    def __init__(self, lease, *, fails=False, close_fails=False, close_status_error=False, **kwargs):
        super().__init__()
        self.lease = lease
        self._prepared_lease = lease
        self.fails = fails
        self.close_fails = close_fails
        self.close_status_error = close_status_error
        self.resource_cleanup_error = None
        self.visible = False
        self.native_closed = False
        self.deleted = False

    def show(self):
        self.visible = True
        if self.fails:
            self.failed.emit("private native diagnostic")
        else:
            self.ready.emit()

    def isVisible(self):
        return self.visible

    def close(self):
        if self.close_fails:
            raise RuntimeError("native resource did not close")
        self.visible = False
        self.native_closed = True
        self.resource_cleanup_error = "RuntimeError" if self.close_status_error else None
        if self.lease is not None:
            lease, self.lease = self.lease, None
            self._prepared_lease = None
            self.lease_released.emit(lease)
        self.closed.emit()

    def deleteLater(self):
        self.deleted = True

    def switch_model(self, lease):
        if self.fails:
            raise RuntimeError("native avatar is not ready")
        previous, self.lease = self.lease, lease
        self._prepared_lease = lease
        self.lease_released.emit(previous)


@pytest.fixture
def app():
    return QApplication.instance() or QApplication([])


def session_fixture(*, first_fails=True, close_fails=False, close_status_error=False):
    windows = []

    def factory(lease, **kwargs):
        window = Window(lease, fails=first_fails and not windows,
                        close_fails=close_fails and not windows,
                        close_status_error=close_status_error and not windows, **kwargs)
        windows.append(window)
        return window

    session = AvatarSession("unused", loader_factory=Loader, overlay_factory=factory)
    return session, windows


def test_failed_initial_window_releases_after_native_close_and_retry_creates_new_window(app):
    session, windows = session_fixture()
    failures, ready = [], []
    session.failed.connect(lambda generation, code: failures.append((generation, code)))
    session.ready.connect(ready.append)
    lease = object()
    generation = session.load("first")
    session._accept(generation, lease)
    assert session.window is None
    assert windows[0].native_closed and windows[0].deleted
    assert session.loader.released == [lease]
    assert failures == [(generation, "native_render_failed")]
    newer = session.load("retry")
    session._accept(newer, object())
    assert session.window is windows[1] and windows[1].visible
    assert ready == [newer]
    session.close()


def test_stale_failed_window_callback_cannot_close_or_cancel_current_owner(app):
    session, windows = session_fixture()
    session._accept(session.load("first"), object())
    newer = session.load("retry")
    session._accept(newer, object())
    windows[0].failed.emit("late callback")
    assert session.window is windows[1] and windows[1].visible
    assert session.generation == newer
    session.close()


def test_failed_native_close_retains_lease_until_shutdown_retry_succeeds(app):
    session, windows = session_fixture(close_fails=True)
    lease = object()
    session._accept(session.load("first"), lease)
    assert not session.loader.released
    assert windows[0].lease is lease and not windows[0].deleted
    assert not session.shutdown()
    assert not session.loader.released
    windows[0].close_fails = False
    assert session.shutdown()
    assert windows[0].native_closed and windows[0].deleted
    assert session.loader.released == [lease]


def test_failed_native_close_blocks_replacement_and_releases_only_new_candidate(app):
    session, windows = session_fixture(close_fails=True)
    old, candidate = object(), object()
    session._accept(session.load("first"), old)
    failures = []
    session.failed.connect(lambda generation, code: failures.append(code))
    session._accept(session.load("retry"), candidate)
    assert len(windows) == 1
    assert windows[0].lease is old
    assert session.loader.released == [candidate]
    assert failures == ["cleanup_failed"]
    windows[0].close_fails = False
    assert session.shutdown()


def test_swallowed_native_cleanup_error_holds_lease_and_fails_shutdown(app):
    session, windows = session_fixture(close_status_error=True)
    lease = object()
    generation = session.load("first")
    session._accept(generation, lease)
    assert windows[0].native_closed
    assert not windows[0].deleted and not session.loader.released
    candidate = object()
    session._accept(session.load("retry"), candidate)
    assert len(windows) == 1 and session.loader.released == [candidate]
    assert not session.shutdown()
    windows[0].close_status_error = False
    assert session.shutdown()
    assert session.loader.released == [candidate, lease]


def test_switch_lease_callback_starting_new_generation_cannot_emit_old_ready(app):
    session, windows = session_fixture(first_fails=False)
    session._accept(session.load("first"), object())
    ready = []
    session.ready.connect(ready.append)
    window = windows[0]
    window.lease_released.connect(lambda _: session.load("newer selection"))
    generation = session.load("switch")
    session._accept(generation, object())
    assert session.generation > generation
    assert not ready
    session.close()


@pytest.mark.parametrize("close_failure", ["none", "raises", "status"])
def test_post_adoption_switch_exception_keeps_candidate_until_native_cleanup(
        app, monkeypatch, close_failure):
    session, windows = session_fixture(first_fails=False)
    previous, candidate = object(), object()
    session._accept(session.load("first"), previous)
    window = windows[0]
    original_switch = window.switch_model
    failures, ready, release_states = [], [], []
    session.failed.connect(lambda generation, code: failures.append((generation, code)))
    session.ready.connect(ready.append)
    original_release = session.loader.release

    def record_release(lease):
        if lease is candidate:
            release_states.append(window.native_closed and not window.resource_cleanup_error)
        original_release(lease)

    def switch_then_fail(lease):
        original_switch(lease)
        # A final GL cleanup can raise after the replacement has already been
        # adopted, even if no cleanup status was recorded by the native window.
        raise RuntimeError("doneCurrent failed after model adoption")

    monkeypatch.setattr(session.loader, "release", record_release)
    monkeypatch.setattr(window, "switch_model", switch_then_fail)
    window.close_fails = close_failure == "raises"
    window.close_status_error = close_failure == "status"
    generation = session.load("switch")
    session._accept(generation, candidate)
    assert session.window is None
    assert session.generation == generation
    assert failures == [(generation, "cleanup_failed")]
    assert not ready
    if close_failure != "none":
        assert session.loader.released == [previous]
        assert not release_states and not window.deleted
        assert not session.shutdown()
        assert candidate not in session.loader.released
        window.close_fails = window.close_status_error = False
    assert session.shutdown()
    assert window.native_closed and window.deleted
    assert session.loader.released == [previous, candidate]
    assert release_states == [True]


def test_failed_pre_adoption_candidate_cleanup_holds_candidate_and_active_lease(app, monkeypatch):
    session, windows = session_fixture(first_fails=False)
    previous, candidate = object(), object()
    session._accept(session.load("first"), previous)
    window = windows[0]
    failures = []
    session.failed.connect(lambda generation, code: failures.append(code))

    def reject_after_failed_cleanup(lease):
        assert lease is candidate and window._prepared_lease is previous
        window.resource_cleanup_error = "RuntimeError"
        raise RuntimeError("The candidate native renderer did not close")

    monkeypatch.setattr(window, "switch_model", reject_after_failed_cleanup)
    window.close_status_error = True
    session._accept(session.load("switch"), candidate)
    assert session.window is None
    assert failures == ["cleanup_failed"]
    assert not session.loader.released and not window.deleted
    assert not session.shutdown()
    assert not session.loader.released
    window.close_status_error = False
    assert session.shutdown()
    assert window.native_closed and window.deleted
    assert len(session.loader.released) == 2
    assert previous in session.loader.released and candidate in session.loader.released
