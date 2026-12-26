"""Native chat routes photo commands without dialogue or memory evidence."""

from concurrent.futures import Future
from copy import deepcopy
import os
import time

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QSystemTrayIcon

from amika.conversation.voice_input import TranscriptResult
from amika.core.paths import AppPaths
from amika.pap.runtime import PapRuntime
from amika.ui.chat_window import ChatWindow
from test_pap_runtime import Provider as ImageProvider, selected_data
from test_text_chat import Provider as ChatProvider, Registry as ChatRegistry


os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')


def until(predicate, window, app, timeout=4):
    deadline = time.monotonic() + timeout
    while True:
        window._poll()
        app.processEvents()
        if predicate():
            return
        if time.monotonic() >= deadline:
            raise AssertionError('Native photo chat fixture did not settle')
        # processEvents above pumps Qt. Yield the GIL for the Python worker,
        # especially while it imports the optional photo adapters on first use.
        time.sleep(.003)


class MemorySpy:
    def __init__(self):
        self.ready = self.halted = False
        self.retained_owners = []
        self.calls = []
        self.contexts = 0
    def submit(self, operation, payload=None):
        self.calls.append(operation)
        future = Future()
        self.ready = operation == 'open'
        future.set_result({})
        return future
    def capture_context(self):
        self.contexts += 1
        raise AssertionError('Photo commands cannot create memory context')
    def invalidate(self):
        self.ready = False
    def tick(self):
        pass
    def close(self, timeout=0):
        return True
    def shutdown(self, timeout=3):
        return True


class RuntimeOwner:
    """A deterministic bridge owner whose cleanup proof can be withheld."""
    def __init__(self):
        self.ready = self.halted = False
        self.retained_owners = []
        self.stopped = True
        self.calls = []
        self.close_calls = []
        self.value = {'configured': True, 'jobs': [], 'halted': False,
                      'activeJobId': None, 'retainedOwnerCount': 0, 'autoCloseSeconds': 0}
    def submit(self, operation, payload=None):
        self.calls.append((operation, payload))
        future = Future()
        if operation == 'configure':
            self.ready = True
        future.set_result(self.value if operation in ('configure', 'snapshot') else True)
        return future
    def close(self, timeout=0):
        self.close_calls.append(timeout)
        return self.stopped


@pytest.fixture(scope='module')
def app():
    return QApplication.instance() or QApplication(['native-photo-chat-tests'])


@pytest.fixture
def chat(tmp_path, app):
    windows = []
    def create(**kwargs):
        factory = kwargs.pop('registry_factory', lambda: ChatRegistry(ChatProvider([
            {'type': 'text', 'delta': 'Ordinary chat answer.'}, {'type': 'done'}])))
        window = ChatWindow(AppPaths(tmp_path / f'application-{len(windows)}'),
                            registry_factory=factory, **kwargs)
        windows.append(window)
        return window
    yield create
    for window in windows:
        # Ownership failure fixtures remain reported false; the deterministic
        # owner is explicitly stopped so no worker remains after this test.
        for runtime in window.pap._retiring:
            if isinstance(runtime, RuntimeOwner):
                runtime.stopped = True
        cleaned = window.shutdown(3)
        assert cleaned or window.pap.retained_owners or window._halted
        assert not window._worker._thread.is_alive()
        for runtime in window.pap._retiring:
            worker = getattr(runtime, '_worker', None)
            assert worker is None or not worker._thread.is_alive()
        window.deleteLater()
    app.processEvents()


def configure(window, selection, app):
    window.pap.checkbox.setChecked(True)
    dialog = window.pap.open_dialog()
    assert dialog.configure(selection)
    until(lambda: window.pap.ready and not window.pap._pending, window, app)
    return dialog


def test_photo_tray_reuses_dialog_without_work_and_closes_with_chat(chat, monkeypatch):
    monkeypatch.setattr(QSystemTrayIcon, 'isSystemTrayAvailable', lambda: True)
    runtime = RuntimeOwner()
    window = chat(show_tray=True, pap_runtime_factory=lambda *_: runtime)
    control = window.pap
    tray = window.tray
    action = tray.photo_action
    assert tray.isVisible() and not tray.icon().isNull()
    assert action in tray.contextMenu().actions()
    assert action.text() == 'Photos / PAP' and not action.isEnabled()
    action.trigger()
    assert control.runtime is None and control.dialog is None

    control.checkbox.setChecked(True)
    assert action.isEnabled()
    action.trigger()
    dialog = control.dialog
    assert dialog is not None and dialog.isVisible()
    dialog.showMinimized()
    control.button.click()
    assert control.dialog is dialog and not dialog.isMinimized()
    dialog.hide()
    action.trigger()
    assert control.dialog is dialog and dialog.isVisible() and not runtime.calls

    control.checkbox.setChecked(False)
    assert not action.isEnabled() and not dialog.isVisible()
    window.close()
    assert not tray.isVisible() and not action.isEnabled()


def test_photo_button_remains_available_without_system_tray(chat, monkeypatch):
    monkeypatch.setattr(QSystemTrayIcon, 'isSystemTrayAvailable', lambda: False)
    window = chat(show_tray=True, pap_runtime_factory=lambda *_: RuntimeOwner())
    assert window.tray is None
    window.pap.checkbox.setChecked(True)
    window.pap.button.click()
    assert window.pap.dialog is not None and window.pap.dialog.isVisible()


def test_default_off_photo_words_remain_ordinary_chat_without_pap_access(chat, app):
    calls = []
    def forbidden(paths, registry):
        calls.append('pap')
        raise AssertionError('Default-off photos must not construct a runtime')
    window = chat(pap_runtime_factory=forbidden)
    assert not window.pap.enabled and window.pap.runtime is None
    assert not window.paths.root.exists() and not calls
    window.input.setPlainText('pap dong')
    assert window.send()
    until(lambda: window.active_turn is None, window, app)
    assert not calls and window.pap.runtime is None
    assert window._history == [{'role': 'user', 'content': 'pap dong'},
                               {'role': 'assistant', 'content': 'Ordinary chat answer.'}]
    assert not (window.paths.root / 'pap').exists()


def test_enabled_unconfigured_photo_preserves_draft_and_opens_selection(chat, app):
    owners, registries = [], []
    def pap_factory(paths, registry):
        value = PapRuntime(paths, registry)
        owners.append(value)
        return value
    window = chat(registry_factory=lambda: registries.append('forbidden'), pap_runtime_factory=pap_factory)
    window.pap.checkbox.setChecked(True)
    window.input.setPlainText('pap dong')
    assert not window.send()
    assert window.input.toPlainText() == 'pap dong'
    assert window.pap.dialog is not None and window.pap.dialog.isVisible()
    assert owners[0]._worker is None and owners[0].manager is None
    assert not registries and not window._history and not window._bubbles
    assert not window.paths.root.exists()


def test_typed_photo_keeps_existing_history_and_enabled_memory_untouched(chat, app, tmp_path, monkeypatch):
    selection, data = selected_data(tmp_path)
    memory = MemorySpy()
    providers = []
    def pap_factory(paths, registry):
        def provider(config):
            value = ImageProvider(data)
            providers.append(value)
            return value
        return PapRuntime(paths, registry, provider_factories={'comfyui': provider})
    window = chat(pap_runtime_factory=pap_factory, memory_runtime_factory=lambda paths, registry: memory)
    window.input.setPlainText('An ordinary question.')
    assert window.send()
    until(lambda: window.active_turn is None, window, app)
    history, bubbles, generation = deepcopy(window._history), list(window._bubbles), window._generation
    mailbox = window._service.mailbox
    submitted = []
    def unexpected_chat_command(command):
        submitted.append(command)
        raise AssertionError('Photo requests cannot submit a chat command')
    monkeypatch.setattr(window._worker, 'submit', unexpected_chat_command)
    window.memory.checkbox.setChecked(True)
    until(lambda: window.memory.ready, window, app)
    attached = []
    monkeypatch.setattr(window, '_attach_memory', lambda *args: attached.append(args))
    dialog = configure(window, selection, app)
    window.input.setPlainText('pap dong di cafe')
    assert window.send()
    until(lambda: bool(window.pap.last_snapshot['jobs']) and
          window.pap.last_snapshot['jobs'][0]['state'] == 'ready' and window.pap.settled, window, app)
    job = window.pap.last_snapshot['jobs'][0]
    assert job['output']['token'] and isinstance(job['caption'], str) and dialog.image.pixmap() is not None
    assert window._active is None and window._service.mailbox is mailbox and not submitted
    assert window._history == history and window._bubbles == bubbles and window._generation == generation
    assert not attached and memory.calls == ['open'] and memory.contexts == 0
    assert window.speech.packet is None and not (window.paths.root / 'memory').exists()
    assert providers[0].closed and window.input.toPlainText() == ''


@pytest.mark.parametrize('offset', [-1, 1], ids=['retired-generation', 'future-generation'])
def test_stt_generation_is_rejected_before_photo_dispatch(chat, app, offset, monkeypatch):
    owner = RuntimeOwner()
    window = chat(pap_runtime_factory=lambda paths, registry: owner)
    configure(window, {}, app)
    assert window.clear_chat()
    expected = window._generation + 1
    result = TranscriptResult('stt-owned-turn', expected + offset, 'pap dong', 'completed')
    requests, dialogs = [], []
    monkeypatch.setattr(window.pap, 'request', lambda *args, **kwargs: requests.append((args, kwargs)))
    monkeypatch.setattr(window.pap, 'open_dialog', lambda: dialogs.append('opened'))
    assert not window._send_text(result.text, turn_id=result.command_id, generation=result.generation)
    assert not requests and not dialogs and not window._history and not window._bubbles
    assert not any(operation == 'request' for operation, payload in owner.calls)


def test_stop_cancels_active_and_all_queued_photos_without_dialogue(chat, app, tmp_path):
    selection, data = selected_data(tmp_path)
    selection['maxQueue'] = 2
    providers = []
    def pap_factory(paths, registry):
        def provider(config):
            value = ImageProvider(data, blocked=True)
            providers.append(value)
            return value
        return PapRuntime(paths, registry, provider_factories={'comfyui': provider})
    window = chat(pap_runtime_factory=pap_factory)
    configure(window, selection, app)
    for index in range(3):
        window.input.setPlainText(f'pap dong {index}')
        assert window.send()
        until(lambda: not window.pap._pending, window, app)
    until(lambda: len(window.pap.last_snapshot['jobs']) == 3 and providers and
          providers[0].started.is_set(), window, app)
    assert window.stop_button.isEnabled()
    QTest.mouseClick(window.stop_button, Qt.MouseButton.LeftButton)
    until(lambda: window.pap.settled and all(job['state'] == 'cancelled'
          for job in window.pap.last_snapshot['jobs']), window, app)
    assert len(providers) == 1 and providers[0].closed
    assert window.pap.last_snapshot['quota']['count'] == 1
    assert window.pap.last_snapshot['quota']['reserved'] == 0
    assert not window._history and not window._bubbles and window._active is None
    assert not window.speech.packet and not (window.paths.root / 'pap' / 'outputs').exists()


@pytest.mark.parametrize('active,count', [('still-owned', 0), (None, 1)],
                         ids=['terminal-active-owner', 'terminal-retained-owner'])
def test_terminal_photo_keeps_stop_and_shutdown_owned(chat, app, active, count):
    owner = RuntimeOwner()
    owner.stopped = False
    owner.value.update({'activeJobId': active, 'retainedOwnerCount': count,
                        'jobs': [{'id': 'still-owned', 'state': 'cancelled', 'output': None}]})
    window = chat(pap_runtime_factory=lambda paths, registry: owner)
    configure(window, {}, app)
    window._poll()
    assert window.pap.busy and not window.pap.settled and window.stop_button.isEnabled()
    QTest.mouseClick(window.stop_button, Qt.MouseButton.LeftButton)
    assert ('cancel', {'job_id': None}) in owner.calls
    until(lambda: not window.pap._pending, window, app)
    assert not window.shutdown(0)
    assert owner in window.pap.retained_owners and owner in window.pap._retiring
    assert window._closing and window.pap.runtime is None and not window.pap.checkbox.isEnabled()
    assert owner.close_calls and all(value == 0 for value in owner.close_calls)
    assert not window._history and not window._bubbles
