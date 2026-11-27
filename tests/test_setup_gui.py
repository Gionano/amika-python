import os
import time
from types import SimpleNamespace

import pytest
from PySide6.QtCore import QObject, Signal, QEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QSystemTrayIcon

from amika.core.paths import AppPaths
from amika.avatar.file_worker import AvatarFileResult
from amika.settings.schema import SettingsError
from amika.ui.setup_window import SetupWindow
from test_setup_avatar_settings import ManualAvatarRuntime, avatar_snapshot

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


class _Preferences(QObject):
    loaded = Signal(object)
    saved = Signal(object)
    prepared = Signal(object)
    failed = Signal(str)

    def __init__(self, root, parent=None):
        super().__init__(parent)
        self.root = root
        self.reads = 0
        self.saves = []
        self.cancels = 0
        self.closed = False
        self.shutdowns = []
        self.busy = False

    def read(self):
        self.reads += 1
        self.loaded.emit({"backend": "legacy"})

    def save(self, selection):
        self.saves.append(selection)

    def cancel(self):
        self.cancels += 1

    def close(self):
        self.closed = True

    def shutdown(self, timeout):
        self.shutdowns.append(timeout)
        return True


@pytest.fixture(scope="module")
def qt_application():
    app = QApplication.instance() or QApplication(["amika-gui-tests"])
    yield app


@pytest.fixture
def window(tmp_path, qt_application):
    wizard = SetupWindow(AppPaths(tmp_path).ensure(), preferences_factory=_Preferences,
                         avatar_runtime_factory=ManualAvatarRuntime)
    await_settings(wizard, qt_application)
    wizard.avatar_settings_runtime.complete(avatar_snapshot(tmp_path))
    yield wizard
    wizard.close()
    assert wizard.shutdown_avatar_loading()
    wizard.deleteLater()
    qt_application.sendPostedEvents(None, QEvent.Type.DeferredDelete)


def await_settings(window, app):
    deadline = time.monotonic() + 5
    while window._settings_pending is not None:
        assert time.monotonic() < deadline, window.settings_status.text()
        app.processEvents()
        window._poll_settings()
        QTest.qWait(1)
    assert window._settings_ready, window.settings_status.text()


def save_chat(window, app):
    assert window._save_chat() is False
    future = window._settings_pending['future']
    await_settings(window, app)
    return future.result()


def admit_avatar_preview(window):
    operation, payload, _ = window.avatar_runtime.calls[-1]
    assert operation == 'validate'
    window.avatar_runtime.complete(dict(model_path=payload['model_path'], renderer=payload['renderer'],
        reference_count=1, expression_count=0, motion_group_count=0))


def configure_chat(window):
    window.base_url.setText("http://127.0.0.1:8000/v1")
    window.chat_model.setText("fixture-model")


def test_stale_gui_draft_cannot_overwrite_concurrent_settings(window, qt_application):
    configure_chat(window)
    window.settings.set_language("en", 0)
    with pytest.raises(SettingsError) as caught:
        save_chat(window, qt_application)
    assert caught.value.code == "CONFLICT"
    assert window.settings.read()["profiles"] == {}
    window.reload_settings('chat')
    await_settings(window, qt_application)
    assert window.language_choice.currentData() == "en"
    configure_chat(window)
    save_chat(window, qt_application)
    assert window.draft_version == 2
    assert window.progress.read()["completedSteps"] == ["chat"]


def test_invalid_chat_model_does_not_commit_partial_profile_or_key(window, qt_application):
    configure_chat(window)
    window.chat_model.setText("C:/not-a-model")
    window.api_key.setText("secret-fixture-for-invalid-draft")
    with pytest.raises(SettingsError):
        save_chat(window, qt_application)
    assert window.settings.read()["profiles"] == {}
    assert not window.paths.secrets_file.exists()


def test_setup_opens_one_lazy_chat_owner_and_shuts_it_down(window, qt_application, monkeypatch):
    monkeypatch.setattr(QSystemTrayIcon, 'isSystemTrayAvailable', lambda: True)
    configure_chat(window)
    save_chat(window, qt_application)
    window._open_chat()
    owner = window.chat_window
    assert owner is not None and owner.active_turn is None
    tray = owner.pap.tray
    assert tray is not None and tray.isVisible() and not owner.pap.tray_action.isEnabled()
    assert not window.paths.secrets_file.exists()
    window._open_chat()
    assert window.chat_window is owner and window._chat_owners == [owner]
    assert owner.pap.tray is tray
    assert window.shutdown_avatar_loading()
    assert not tray.isVisible()
    assert owner._worker_closed and not owner._worker._thread.is_alive()


def test_setup_waits_for_retired_memory_before_creating_another_chat(window, qt_application):
    configure_chat(window)
    save_chat(window, qt_application)
    window._open_chat()
    owner = window.chat_window

    class RetiringMemory:
        stopped = False
        halted = False
        retained_owners = ()

        def close(self, timeout=0):
            return self.stopped

    memory = RetiringMemory()
    owner.memory._retiring.append(memory)
    owner.close()
    window._open_chat()
    assert window.chat_window is owner and window._chat_owners == [owner]
    assert 'memory cleanup' in window.avatar_status.text()
    memory.stopped = True
    owner.memory.tick()
    assert owner.shutdown()
    window._open_chat()
    assert window.chat_window is not owner
    assert window.shutdown_avatar_loading()


def test_profile_tombstone_does_not_crash_setup(window, qt_application):
    current = window.settings.read()
    window.settings.store.update(current["version"], lambda doc: {**doc, "profiles": {"setup-chat": None}})
    window.reload_settings('chat')
    await_settings(window, qt_application)
    assert window.chat_model.text() == ""


def test_missing_avatar_resumes_avatar_step(window, qt_application):
    window.progress.complete("language")
    window.progress.complete("avatar", avatarPath="C:/unavailable/model.model3.json")
    task = SimpleNamespace(stopped=True, result=AvatarFileResult(False, "invalid_model"),
        poll=lambda: True, cancel=lambda: None, close=lambda timeout: True)
    resumed = SetupWindow(window.paths, preferences_factory=_Preferences,
                         avatar_runtime_factory=ManualAvatarRuntime,
                         filetask_factory=lambda *args, **kwargs: task)
    await_settings(resumed, qt_application)
    resumed.avatar_settings_runtime.complete(avatar_snapshot(window.paths.root,
        avatar='C:/unavailable/model.model3.json', completed=('language', 'avatar')))
    assert resumed.startId() == 1
    resumed.avatar_settings_runtime.complete(None, status='failed', code='INVALID_MODEL')
    assert resumed.startId() == 1
    resumed.close()
    assert resumed.shutdown_avatar_loading()
    resumed.deleteLater()
    qt_application.sendPostedEvents(None, QEvent.Type.DeferredDelete)


def test_changed_draft_rejects_old_provider_test_result(window):
    previous = window.test_generation
    window.base_url.setText("http://127.0.0.1:9999/v1")
    window._show_provider_test(previous, {"available": True, "code": None})
    assert window.test_status.text() == ""


def test_reloading_form_invalidates_provider_test_result(window, qt_application):
    previous = window.test_generation
    window.settings.set_language("en", 0)
    window.chat_model.setText("different-draft")
    window.reload_settings('chat')
    await_settings(window, qt_application)
    window._show_provider_test(previous, {"available": True, "code": None})
    assert window.test_status.text() == ""


class _PendingAvatarLoader:
    def __init__(self):
        self.generation = 0
        self.cancel_calls = 0

    def cancel(self):
        self.generation += 1
        self.cancel_calls += 1


class _PendingAvatarSession(QObject):
    """Manually deliver preparation results without native resources or I/O."""

    ready = Signal(int)
    failed = Signal(int, str)

    def __init__(self, cache_root, parent=None, *, renderer_settings=None):
        super().__init__(parent)
        self.cache_root = cache_root
        self.renderer_settings = renderer_settings
        self.renderer_choices = []
        self.loader = _PendingAvatarLoader()
        self.window = object()
        self.loads = []
        self.close_calls = 0
        self.shutdown_calls = []

    @property
    def generation(self):
        return self.loader.generation

    def load(self, path):
        self.loader.generation += 1
        self.loads.append(path)
        return self.generation

    def set_renderer_selection(self, selection):
        self.renderer_choices.append(selection)

    def close(self):
        self.close_calls += 1
        self.loader.cancel()

    def shutdown(self, timeout):
        self.shutdown_calls.append(timeout)
        return True


@pytest.fixture
def pending_avatar(monkeypatch, window):
    import amika.ui.avatar_loader as avatar_loader

    monkeypatch.setattr(avatar_loader, "AvatarSession", _PendingAvatarSession)
    window.avatar_path.setText(str(window.paths.root / "fixture.model3.json"))
    assert window.avatar_session is None
    window._test_avatar()
    admit_avatar_preview(window)
    return window.avatar_session


def test_avatar_test_waits_for_current_preparation_result(window, pending_avatar):
    assert pending_avatar.loads == [window.avatar_path.text()]
    assert pending_avatar.cache_root == window.paths.child("cache/avatar-prepared")
    assert not window.inspect_button.isEnabled()
    assert window.avatar_window is None
    pending_avatar.ready.emit(pending_avatar.generation)
    assert window.inspect_button.isEnabled()
    assert window.avatar_window is pending_avatar.window
    assert window.avatar_status.text() == "Avatar siap."


@pytest.mark.parametrize("result", ["ready", "failed"])
def test_changed_avatar_path_cancels_pending_and_rejects_late_result(
        window, pending_avatar, result):
    previous = pending_avatar.generation
    window.avatar_path.setText(str(window.paths.root / "replacement.model3.json"))
    assert pending_avatar.loader.cancel_calls == 1
    assert pending_avatar.generation > previous
    assert window.inspect_button.isEnabled()
    assert window.avatar_status.text() == ""
    if result == "ready":
        pending_avatar.ready.emit(previous)
    else:
        pending_avatar.failed.emit(previous, "native_load_failed")
    assert window.avatar_window is None
    assert window.avatar_status.text() == ""


def test_avatar_retry_preserves_pending_status_against_old_results(window, pending_avatar):
    previous = pending_avatar.generation
    pending_avatar.failed.emit(previous, "native_load_failed")
    assert window.inspect_button.isEnabled()
    assert "native_load_failed" in window.avatar_status.text()

    window._test_avatar()
    admit_avatar_preview(window)
    assert window.avatar_session is pending_avatar
    assert len(pending_avatar.loads) == 2
    assert pending_avatar.generation > previous
    pending_status = window.avatar_status.text()
    pending_avatar.ready.emit(previous)
    pending_avatar.failed.emit(previous, "cleanup_failed")
    assert not window.inspect_button.isEnabled()
    assert window.avatar_status.text() == pending_status

    pending_avatar.ready.emit(pending_avatar.generation)
    assert window.inspect_button.isEnabled()
    assert window.avatar_status.text() == "Avatar siap."


def test_explicit_avatar_retry_waits_for_failed_child_exit(window, pending_avatar):
    from types import SimpleNamespace
    pending_avatar.window = None
    process = SimpleNamespace(stopped=False)
    pending_avatar._retired = [SimpleNamespace(process=process)]
    generation, loads = pending_avatar.generation, list(pending_avatar.loads)
    window._test_avatar()
    assert pending_avatar.generation == generation and pending_avatar.loads == loads
    assert "still stopping" in window.avatar_status.text()
    assert window.inspect_button.isEnabled()
    process.stopped = True
    window._test_avatar()
    admit_avatar_preview(window)
    assert pending_avatar.generation > generation and len(pending_avatar.loads) == len(loads) + 1


def test_closing_setup_cancels_avatar_and_defers_join_until_shutdown(window, pending_avatar):
    previous = pending_avatar.generation
    pending_status = window.avatar_status.text()
    window.reject()
    assert window._closing
    assert pending_avatar.close_calls == 1
    assert pending_avatar.loader.cancel_calls == 1
    assert pending_avatar.shutdown_calls == []
    assert window.avatar_window is None

    pending_avatar.ready.emit(previous)
    pending_avatar.failed.emit(previous, "native_load_failed")
    pending_avatar.ready.emit(pending_avatar.generation)
    pending_avatar.failed.emit(pending_avatar.generation, "cleanup_failed")
    assert window.avatar_window is None
    assert window.avatar_status.text() == pending_status
    window._test_avatar()
    assert len(pending_avatar.loads) == 1

    assert window.shutdown_avatar_loading(timeout=0.125)
    assert len(pending_avatar.shutdown_calls) == 1
    assert 0 < pending_avatar.shutdown_calls[0] <= 0.125
