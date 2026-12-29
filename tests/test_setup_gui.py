import os
from threading import get_ident
import time
from types import SimpleNamespace

import pytest
from PySide6.QtCore import QObject, Signal, QEvent
from PySide6.QtGui import QImage
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QSystemTrayIcon, QWizard

from amika.core.paths import AppPaths
from amika.avatar.file_worker import AvatarFileResult
from amika.avatar.selection_store import read_avatar_settings
from amika.settings.forms import resume_steps
from amika.settings.schema import SettingsError
from amika.settings.service import SettingsService
from amika.setup.progress import STEP_NAMES, SetupProgress
from amika.ui.settings_forms import FormWidget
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


def admit_avatar_validation(window):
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
    tray = owner.tray
    assert tray is not None and tray.isVisible() and not tray.photo_action.isEnabled()
    assert not window.paths.secrets_file.exists()
    window._open_chat()
    assert window.chat_window is owner and window._chat_owners == [owner]
    assert owner.tray is tray
    assert owner.isVisible() and not window.isVisible()
    assert owner.parentWidget() is None and owner.windowHandle().transientParent() is None
    assert not owner.windowIcon().isNull() and not tray.icon().isNull()
    quit_requests = []
    monkeypatch.setattr(QApplication, 'quit', lambda: quit_requests.append(True))
    tray.exit_action.trigger()
    assert len(quit_requests) == 1 and window._closing and owner._closing
    assert window.shutdown_avatar_loading()
    assert not tray.isVisible()
    assert owner._worker_closed and not owner._worker._thread.is_alive()


def test_avatar_tray_survives_deleted_actions_polling_and_shutdown(window, qt_application, monkeypatch):
    monkeypatch.setattr(QSystemTrayIcon, 'isSystemTrayAvailable', lambda: True)
    configure_chat(window)
    save_chat(window, qt_application)
    window._open_chat()
    chat = window.chat_window
    tray = chat.tray
    avatar = tray.avatar_actions
    original = [action.text() for action in avatar.menu.actions()]
    assert len(original) == 5
    avatar.visibility.deleteLater()
    qt_application.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    chat._poll()
    assert [action.text() for action in avatar.menu.actions()] == original
    avatar.menu.clear()
    chat.settings_button.setEnabled(False)
    chat._poll()
    assert [action.text() for action in avatar.menu.actions()] == original
    assert not avatar.visibility.isEnabled()
    assert tray.isVisible() and tray.settings_action.isEnabled()
    chat.close()
    avatar.menu.deleteLater()
    qt_application.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    chat._buttons()
    tray.close()
    assert not tray.isVisible()


def test_setup_tray_tracks_only_the_active_witch_renderer(window, qt_application, monkeypatch):
    monkeypatch.setattr(QSystemTrayIcon, 'isSystemTrayAvailable', lambda: True)
    bindings = {}
    monkeypatch.setattr('amika.desktop.shortcuts.register_desktop_shortcuts',
                        lambda app, handlers, *, data_root: bindings.update(handlers))
    configure_chat(window)
    save_chat(window, qt_application)
    window._open_chat()
    tray = window.chat_window.tray
    actions = tray.avatar_actions
    assert not actions.visibility.isEnabled() and not actions.click_through.isEnabled()
    assert not actions.show_desktop.isEnabled()

    class Overlay:
        presentation = (True, False)
        presentation_pending = False
        edit_mode = False
        reset_requests = 0

        def set_presentation(self, *, visible, click_through, edit_mode=None, reset_bounds=False):
            self.presentation = (visible, click_through)
            if edit_mode is not None:
                self.edit_mode = edit_mode
            self.reset_requests += int(reset_bounds)

    active = Overlay()
    session = SimpleNamespace(window=active, closed=False, is_suspended=False,
                              presentation_target='desktop', target_pending=False, scene_image=QImage,
                              close=lambda: None, shutdown=lambda timeout: True)
    requests = []

    def move_witch(target):
        requests.append(target)
        session.target_pending = True
        return True

    session.set_presentation_target = move_witch
    window.avatar_session = session
    actions.visibility.deleteLater()
    qt_application.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    tray.refresh()
    assert actions.visibility.isChecked() and actions.click_through.isEnabled()
    actions.click_through.trigger()
    bindings['edit']()
    tray.refresh()
    assert active.edit_mode and actions.edit.isChecked() and not actions.click_through.isEnabled()
    assert not actions.click_through.isChecked()
    actions.reset.trigger()
    assert active.reset_requests == 1
    bindings['visibility']()
    tray.refresh()
    assert active.presentation == (False, True)
    assert not actions.visibility.isChecked() and not actions.click_through.isEnabled()
    actions.visibility.trigger()
    assert active.presentation == (True, True) and active.edit_mode
    actions.edit.trigger()
    assert not active.edit_mode and actions.click_through.isChecked()

    assert actions.show_desktop.isChecked() and actions.show_desktop.isEnabled()
    actions.show_desktop.trigger()
    assert requests == ['scene'] and not actions.show_desktop.isEnabled()
    assert actions.show_desktop.isChecked()
    session.target_pending = False
    session.presentation_target = 'scene'
    active.presentation = None
    tray.refresh()
    assert not actions.show_desktop.isChecked() and actions.show_desktop.isEnabled()
    assert actions.visibility.isEnabled() and not actions.edit.isEnabled()
    binding = window.chat_window.scene_binding
    assert binding.avatar_visible
    bindings['visibility']()
    assert not binding.avatar_visible and active.presentation is None
    actions.show_desktop.trigger()
    assert requests == ['scene', 'desktop'] and session.window is active
    session.target_pending = False
    session.presentation_target = 'desktop'
    active.presentation = (True, True)

    session.window = Overlay()
    tray.refresh()
    assert actions.visibility.isChecked() and not actions.click_through.isChecked()
    actions.visibility.trigger()
    assert active.presentation == (True, True) and session.window.presentation == (False, False)
    session.is_suspended = True
    tray.refresh()
    assert not actions.visibility.isEnabled()
    bindings['visibility']()
    assert session.window.presentation == (False, False)


def test_setup_tray_refreshes_and_updates_windows_startup_off_the_gui_thread(
        window, qt_application, monkeypatch):
    monkeypatch.setattr(QSystemTrayIcon, 'isSystemTrayAvailable', lambda: True)
    messages = []
    monkeypatch.setattr(QSystemTrayIcon, 'showMessage', lambda _tray, *args: messages.append(args[1]))

    class Startup:
        enabled = denied = unreadable = False

        def __init__(self):
            self.calls = []

        def registered(self):
            self.calls.append(('read', get_ident()))
            if self.unreadable:
                raise OSError
            return self.enabled

        def set_registered(self, enabled):
            self.calls.append((enabled, get_ident()))
            if self.denied:
                raise OSError
            self.enabled = enabled
            return self.registered()

    def settle(owner):
        deadline = time.monotonic() + 3
        while owner._future is not None:
            assert time.monotonic() < deadline
            QTest.qWait(5)

    startup = Startup()
    window._windows_startup = startup
    configure_chat(window)
    save_chat(window, qt_application)
    window._open_chat()
    tray = window.chat_window.tray
    owner = tray.startup_action
    action = owner.action
    menu = tray.contextMenu()
    assert action.text() == 'Mulai bersama Windows' and not action.isEnabled()
    assert not startup.calls

    menu.aboutToShow.emit()
    settle(owner)
    assert action.isEnabled() and not action.isChecked()
    assert [request for request, _ in startup.calls] == ['read']
    action.trigger()
    assert not action.isChecked() and not action.isEnabled()
    settle(owner)
    assert startup.enabled and action.isChecked() and action.isEnabled()

    startup.denied = True
    action.trigger()
    settle(owner)
    assert startup.enabled and action.isChecked() and action.isEnabled()
    assert messages == ['Pengaturan mulai bersama Windows gagal diubah.']
    startup.denied = False
    action.trigger()
    settle(owner)
    assert not startup.enabled and not action.isChecked()

    startup.unreadable = True
    menu.aboutToShow.emit()
    settle(owner)
    assert action.text() == 'Mulai bersama Windows (tidak tersedia)' and not action.isEnabled()
    startup.unreadable = False
    startup.enabled = True
    window.chat_window.language = 'en'
    menu.aboutToShow.emit()
    settle(owner)
    assert action.text() == 'Start with Windows' and action.isChecked()
    assert all(thread != get_ident() for _, thread in startup.calls)

    tray.close()
    calls = len(startup.calls)
    menu.aboutToShow.emit()
    assert not action.isEnabled() and len(startup.calls) == calls


def test_setup_waits_for_retired_memory_before_creating_another_chat(window, qt_application):
    configure_chat(window)
    save_chat(window, qt_application)
    window._open_chat(show=False)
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
    window._open_chat(show=False)
    assert window.chat_window is owner and window._chat_owners == [owner]
    assert 'memory cleanup' in window.avatar_status.text()
    memory.stopped = True
    owner.memory.tick()
    assert owner.shutdown()
    window._open_chat(show=False)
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
    closed = is_suspended = False

    def __init__(self, cache_root, parent=None, *, renderer_settings=None, placement_path=None):
        super().__init__(parent)
        self.cache_root = cache_root
        self.renderer_settings = renderer_settings
        self.placement_path = placement_path
        self.renderer_choices = []
        self.loader = _PendingAvatarLoader()
        self.window = SimpleNamespace(presentation=None, presentation_pending=False, edit_mode=False)
        self.loads = []
        self.presentation_target = 'desktop'
        self.scene_frame = QImage(2, 2, QImage.Format.Format_RGBA8888)
        self.scene_frame.fill(0xff556677)
        self.close_calls = 0
        self.shutdown_calls = []

    @property
    def generation(self):
        return self.loader.generation

    def load(self, path, *, presentation_target='desktop'):
        self.loader.generation += 1
        self.loads.append(path)
        self.presentation_target = presentation_target
        return self.generation

    def scene_image(self):
        return self.scene_frame

    def set_renderer_selection(self, selection):
        self.renderer_choices.append(selection)

    def close(self):
        self.close_calls += 1
        self.loader.cancel()

    def shutdown(self, timeout):
        self.shutdown_calls.append(timeout)
        return True


@pytest.fixture
def launch_setup(tmp_path, qt_application, monkeypatch):
    monkeypatch.setattr('amika.ui.avatar_loader.AvatarSession', _PendingAvatarSession)
    owners = []

    class ObservedSetup(SetupWindow):
        setup_shows = 0

        def showEvent(self, event):
            self.setup_shows += 1
            super().showEvent(event)

    def launch(completed=(), *, provider_unavailable=False, vision_commentary=False):
        paths = AppPaths(tmp_path).ensure()
        if 'chat' in completed:
            profile = {'adapter': 'openaiCompatible', 'baseUrl': 'http://127.0.0.1:1/v1'}
            if vision_commentary:
                profile['flags'] = {'supportsImages': True}
            if provider_unavailable:
                monkeypatch.delenv('AMIKA_STARTUP_TEST_MISSING_KEY', raising=False)
                profile['apiKeyEnv'] = 'AMIKA_STARTUP_TEST_MISSING_KEY'
            settings = SettingsService(paths)
            document = settings.save_form('chat', {
                'profiles': {'fixture': profile},
                'slots': {'llm': {'profile': 'fixture', 'model': 'fixture'}},
            }, 0)
            if vision_commentary:
                document = settings.save_form('voice', {'preferences': {'voiceEnabled': False}},
                                              document['version'])
                settings.save_form('vision', {
                    'slots': {'vision': {'profile': 'fixture', 'model': 'vision-fixture'},
                              'visionFilter': {'followLlm': True}},
                    'preferences': {'visionEnabled': True, 'visionCommentaryEnabled': True},
                }, document['version'])
        progress = SetupProgress(paths)
        for step in completed:
            values = {'avatarPath': str(tmp_path / 'Witch.model3.json')} if step == 'avatar' else {}
            progress.complete(step, **values)
        wizard = ObservedSetup(paths, avatar_runtime_factory=ManualAvatarRuntime)
        owners.append(wizard)
        presented = []
        wizard.launch_window_ready.connect(lambda surface: presented.append((surface, surface.isVisible())))
        wizard.open_from_launcher()
        assert not wizard.isVisible() and wizard.chat_window is None
        await_settings(wizard, qt_application)
        if wizard.avatar_runtime.work_pending:
            assert wizard.avatar_runtime.calls[-1][0] == 'load'
            wizard.avatar_runtime.complete(read_avatar_settings(paths.root))
        return wizard, presented

    yield launch
    for wizard in owners:
        wizard.close()
        if wizard.avatar_runtime.work_pending:
            wizard.avatar_runtime.complete(status='failed')
        assert wizard.shutdown_avatar_loading()
        wizard.deleteLater()
    qt_application.sendPostedEvents(None, QEvent.Type.DeferredDelete)


def await_launch(app, predicate):
    deadline = time.monotonic() + 5
    while not predicate():
        assert time.monotonic() < deadline, 'Launcher did not finish the expected phase'
        app.processEvents()
        QTest.qWait(1)


@pytest.mark.parametrize('completed,missing', [
    ((), 'language'), (('language',), 'avatar'), (STEP_NAMES[:2], 'chat'),
    (STEP_NAMES[:-2], 'privacy'),
])
def test_launcher_shows_setup_at_first_incomplete_step(launch_setup, qt_application, completed, missing):
    wizard, presented = launch_setup(completed)
    validation_expected = 'avatar' in completed
    if validation_expected:
        await_launch(qt_application, lambda: wizard.avatar_runtime.work_pending)
        assert wizard.setup_shows == 0
        admit_avatar_validation(wizard)
    await_launch(qt_application, lambda: presented)
    assert presented == [(wizard, True)] and wizard.setup_shows == 1
    assert wizard.currentId() == STEP_NAMES.index(missing)
    assert wizard.avatar_session is wizard.chat_window is None
    assert [op for op, *_ in wizard.avatar_runtime.calls if op == 'validate'] == (
        ['validate'] if validation_expected else []
    )


def test_launcher_checks_saved_chat_before_avatar_without_http_client(
        launch_setup, qt_application, monkeypatch):
    opened = []

    def unexpected_transport(*args, **kwargs):
        opened.append(True)
        raise AssertionError('Checking local prerequisites must not open a transport')

    monkeypatch.setattr('amika.providers.registry.HttpTransport', unexpected_transport)
    wizard, presented = launch_setup(STEP_NAMES[:-1], vision_commentary=True)
    await_launch(qt_application, lambda: wizard.avatar_runtime.work_pending or presented)
    assert not opened and not presented
    assert [op for op, *_ in wizard.avatar_runtime.calls] == ['load', 'validate']


def await_scene_chat(wizard, presented, qt_application):
    runtime = wizard.avatar_runtime
    await_launch(qt_application, lambda: runtime.work_pending or presented)
    assert wizard.setup_shows == 0 and presented == []
    assert [op for op, *_ in runtime.calls] == ['load', 'validate']
    admit_avatar_validation(wizard)
    assert wizard.setup_shows == 0 and presented == []
    session = wizard.avatar_session
    assert session is not None and session.presentation_target == 'scene'
    assert wizard.chat_window is None
    session.ready.emit(session.generation)
    assert not wizard.chat_window.isVisible() and presented == []
    await_launch(qt_application, lambda: presented)
    chat = wizard.chat_window
    assert presented == [(chat, True)] and wizard.setup_shows == 0
    assert not wizard.isVisible() and chat._avatar_session() is session
    assert 'start' in wizard.progress.read()['completedSteps']
    session.ready.emit(session.generation)
    qt_application.processEvents()
    assert presented == [(chat, True)] and wizard._chat_owners == [chat]
    return chat


@pytest.mark.parametrize('saved_steps', [
    STEP_NAMES[:-1], STEP_NAMES, ('language', 'avatar', 'chat', 'privacy'),
], ids=['first-start', 'previous-start', 'required-only'])
def test_launcher_keeps_opening_chat_with_saved_vision_commentary_and_voice_off(
        launch_setup, qt_application, monkeypatch, saved_steps):
    quit_requests = []
    monkeypatch.setattr(QApplication, 'quit', lambda: quit_requests.append(True))
    wizard, presented = launch_setup(saved_steps, vision_commentary=True)
    saved = wizard.settings.read()
    progress = wizard.progress.read()
    assert 'vision' in resume_steps(saved, progress)
    assert set(progress['completedSteps']) == set(saved_steps)
    assert saved['preferences']['voiceEnabled'] is False and saved['slots'].get('tts') is None
    chat = await_scene_chat(wizard, presented, qt_application)
    chat.close()
    await_launch(qt_application, lambda: wizard._closing)
    assert quit_requests == [True] and wizard.avatar_session.close_calls == 1
    assert wizard.shutdown_avatar_loading()

    reopened, presented = launch_setup()
    await_scene_chat(reopened, presented, qt_application)
    assert reopened.settings.read() == saved
    assert set(reopened.progress.read()['completedSteps']) == {*saved_steps, 'start'}


@pytest.mark.parametrize('failure', ['provider', 'renderer'])
def test_launcher_reveals_setup_once_when_saved_companion_cannot_start(
        launch_setup, qt_application, failure):
    wizard, presented = launch_setup(STEP_NAMES[:-1], provider_unavailable=failure == 'provider')
    if failure == 'renderer':
        await_launch(qt_application, lambda: wizard.avatar_runtime.work_pending)
        admit_avatar_validation(wizard)
        session = wizard.avatar_session
        failed_generation = session.generation
        session.window = None
        session.failed.emit(failed_generation, 'renderer_start_failed')
    await_launch(qt_application, lambda: presented)
    assert presented == [(wizard, True)] and wizard.setup_shows == 1
    assert wizard.isVisible() and wizard.chat_window is None
    assert 'start' not in wizard.progress.read()['completedSteps']
    if failure == 'renderer':
        assert session.generation > failed_generation
        session.ready.emit(failed_generation)
    qt_application.processEvents()
    assert presented == [(wizard, True)] and wizard.chat_window is None


def test_text_chat_button_dismisses_setup_without_recording_start(window, qt_application, monkeypatch):
    configure_chat(window)
    save_chat(window, qt_application)
    window.setStartId(window._summary_page_id)
    window.restart()
    window.show()
    assert window.chat_button.isVisible() and window.chat_button.isEnabled()
    quit_requests = []
    monkeypatch.setattr(QApplication, 'quit', lambda: quit_requests.append(True))
    window.chat_button.click()
    chat = window.chat_window
    assert chat is not None and chat.isVisible() and not window.isVisible() and not window._closing
    assert 'start' not in window.progress.read()['completedSteps']
    chat.close()
    qt_application.processEvents()
    assert window._closing and chat._closing and quit_requests == [True]


@pytest.mark.parametrize('initial_failure', ['provider', 'renderer', None])
def test_start_amika_from_saved_setup_and_retry(tmp_path, qt_application, monkeypatch, initial_failure):
    monkeypatch.setattr('amika.ui.avatar_loader.AvatarSession', _PendingAvatarSession)
    monkeypatch.setattr(QSystemTrayIcon, 'isSystemTrayAvailable', lambda: True)
    quit_requests = []
    monkeypatch.setattr(QApplication, 'quit', lambda: quit_requests.append(True))
    profile = dict(adapter='openaiCompatible', baseUrl='http://127.0.0.1:1/v1')
    if initial_failure == 'provider':
        profile['apiKeyEnv'] = 'AMIKA_STARTUP_TEST_MISSING_KEY'
    paths = AppPaths(tmp_path).ensure()
    settings = SettingsService(paths)
    values = {'profiles': {'fixture': profile}, 'slots': {'llm': {'profile': 'fixture', 'model': 'fixture'}}}
    document = settings.save_form('chat', values, 0)
    saved_model = str(tmp_path / 'Witch.model3.json')
    progress = SetupProgress(paths)
    progress.complete('avatar', avatarPath=saved_model)
    for step in STEP_NAMES:
        if step not in ('avatar', 'start'):
            progress.complete(step)
    window = SetupWindow(paths, avatar_runtime_factory=ManualAvatarRuntime)
    window.show()
    runtime = window.avatar_runtime

    def avatar_verified():
        operation, payload, _ = runtime.calls[-1]
        assert operation == 'validate' and payload['model_path'] == saved_model
        runtime.complete(dict(model_path=saved_model, renderer=payload['renderer'],
            reference_count=1, expression_count=0, motion_group_count=0))

    try:
        await_settings(window, qt_application)
        runtime.complete(read_avatar_settings(paths.root))
        avatar_verified()
        assert window.currentId() == window._summary_page_id
        control = window.button(QWizard.WizardButton.FinishButton)
        assert control.isVisible() and control.text() == 'Mulai Amika'
        assert window.avatar_session is window.chat_window is None
        assert not any(form.isVisible() for form in window.findChildren(FormWidget))

        control.click()
        assert not control.isEnabled()
        await_settings(window, qt_application)
        if initial_failure == 'provider':
            assert window.avatar_session is window.chat_window is None
            assert control.isEnabled() and 'Coba' in control.text()
            assert 'penyedia chat' in window.avatar_status.text().lower()
            assert 'start' not in progress.read()['completedSteps']
            document = settings.save_form('chat', {
                **values, 'profiles': {'fixture': {'adapter': 'openaiCompatible',
                                                   'baseUrl': 'http://127.0.0.1:1/v1'}},
            }, document['version'])
            control.click()
            await_settings(window, qt_application)
            assert 'berubah' in window.avatar_status.text() and window.avatar_session is None
            runtime.complete(read_avatar_settings(paths.root))
            control.click()
            await_settings(window, qt_application)

        assert window.chat_window is None and 'start' not in progress.read()['completedSteps']
        avatar_verified()
        session = window.avatar_session
        assert session.loads == [saved_model] and window.chat_window is None
        assert session.presentation_target == 'scene'
        if initial_failure == 'renderer':
            old = session.generation
            session.failed.emit(old, 'renderer_start_failed')
            assert control.isEnabled() and 'Coba' in control.text()
            assert window.chat_window is None and 'start' not in progress.read()['completedSteps']
            control.click()
            await_settings(window, qt_application)
            avatar_verified()
            session.ready.emit(old)
            assert window.chat_window is None and session.loads == [saved_model, saved_model]

        session.ready.emit(session.generation)
        chat = window.chat_window
        assert chat is not None and len(window._chat_owners) == 1, window.avatar_status.text()
        assert not chat.isVisible() and window.isVisible()
        session.ready.emit(session.generation)
        await_settings(window, qt_application)
        assert chat.isVisible() and not window.isVisible() and not window._closing
        assert chat._settings_document['version'] == document['version']
        assert chat._avatar_session() is session and session.window is window.avatar_window
        assert 'start' in progress.read()['completedSteps']
        assert settings.read()['version'] == document['version']
        if initial_failure is None:
            chat.close()
            qt_application.processEvents()
        else:
            chat.tray.exit_action.trigger()
        assert window._closing and chat._closing and session.close_calls == 1
        assert quit_requests == [True]
    finally:
        window.close()
        if runtime.busy:
            runtime.complete(status='failed')
        assert window.shutdown_avatar_loading()
        window.deleteLater()
        qt_application.sendPostedEvents(None, QEvent.Type.DeferredDelete)


@pytest.fixture
def pending_avatar(monkeypatch, window):
    import amika.ui.avatar_loader as avatar_loader

    monkeypatch.setattr(avatar_loader, "AvatarSession", _PendingAvatarSession)
    window.avatar_path.setText(str(window.paths.root / "fixture.model3.json"))
    assert window.avatar_session is None
    window._test_avatar()
    admit_avatar_validation(window)
    return window.avatar_session


def test_avatar_test_waits_for_current_preparation_result(window, pending_avatar):
    assert pending_avatar.loads == [window.avatar_path.text()]
    assert pending_avatar.presentation_target == 'desktop'
    assert pending_avatar.cache_root == window.paths.child("cache/avatar-prepared")
    assert pending_avatar.placement_path == window.paths.avatar_placement_file
    assert not window.inspect_button.isEnabled()
    assert window.avatar_window is None
    pending_avatar.ready.emit(pending_avatar.generation)
    assert window.inspect_button.isEnabled()
    assert window.avatar_window is pending_avatar.window
    assert window.avatar_status.text() == "Avatar siap."


@pytest.mark.parametrize('report', [
    {'graphics_mode': 'system'},
    {'renderer_backend': 'legacy', 'graphics_mode': 'software'},
    {'renderer_backend': 'native-core', 'graphics_mode': 'system'},
], ids=['automatic', 'cpu', 'native-core'])
def test_ready_avatar_receives_playback_until_replaced(window, pending_avatar, report):
    from test_avatar_playback_relay import Proxy, cue

    proxy = Proxy()
    proxy.report = lambda: report
    pending_avatar.window = proxy
    generation = pending_avatar.generation
    pending_avatar.ready.emit(generation)

    clock = window.playback_player.clock
    token = clock.begin('turn', 'speech', 'segment', sample_rate=16000, voice_frames=16000)
    assert window.playback_relay.begin(token, cue())
    clock.advance(token, 4000)
    window.playback_player.position_changed.emit(token, .25)
    assert [packet['operation'] for packet in proxy.packets] == ['begin', 'position']

    replacement = Proxy()
    replacement.report = lambda: report
    current = pending_avatar.load(window.avatar_path.text())
    pending_avatar.window = replacement
    pending_avatar.ready.emit(generation)
    assert window.playback_relay.identity == token
    pending_avatar.ready.emit(current)
    assert proxy.packets[-1]['operation'] == 'cancel'
    assert all(packet['model_session'] == generation for packet in proxy.packets)
    assert window.playback_relay.model_session == current
    window.playback_player.position_changed.emit(token, .25)
    assert not replacement.packets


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
    admit_avatar_validation(window)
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
    admit_avatar_validation(window)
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
