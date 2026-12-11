"""Saved native preferences fence old work and require confirmed owner cleanup."""

import asyncio
from concurrent.futures import Future
import os
from threading import Event, get_ident
import time
from types import SimpleNamespace

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

import pytest
from PySide6.QtCore import Signal
from PySide6.QtWidgets import QApplication, QDialog, QSystemTrayIcon

from amika.audio.wasapi_player import WasapiPcmPlayer
from amika.conversation.proactive import ProactiveConversation
from amika.core.paths import AppPaths
from amika.settings.schema import empty_settings
from amika.ui.avatar_playback import AvatarPlaybackRelay
from amika.ui.chat_window import ChatWindow
from amika.ui.vision_monitor import VisionMonitor
from amika.vision.session import VisionSession
from test_avatar_playback_relay import Proxy, Worker
from test_chat_gui import GatedProvider
from test_hearing_gui import Listening
from test_memory_control import Runtime as MemoryRuntime
from test_pap_gui import Runtime as PhotoRuntime
from test_text_chat import Provider, Registry
from test_vision_session import Capture as VisionCapture
from test_vision_capture_service import Registry as VisionRegistry
from test_voice_input_gui import Capture as MicrophoneCapture


def document(version=1, **preferences):
    value = empty_settings()
    value.update(version=version, ui={'language': 'en'}, preferences=preferences)
    return value


def until(predicate, windows, app, timeout=3):
    deadline = time.monotonic() + timeout
    while not predicate():
        for window in windows:
            window._poll()
        app.processEvents()
        assert time.monotonic() < deadline, 'Preference fixture did not settle.'
        time.sleep(.002)
    app.processEvents()


class SettingsLoader:
    def __init__(self, paths):
        self.paths = paths
        self.future = Future()
        self.clean = self.halted = False
        self.close_calls = []

    def submit(self, operation):
        assert operation == 'load'
        return self.future

    def close(self, timeout=0):
        self.close_calls.append(timeout)
        return self.clean

    def shutdown(self, timeout=3):
        return self.close(timeout)


class SettingsDialog(QDialog):
    privacy_saved = Signal(object)
    saved = Signal(object)

    def __init__(self, paths, parent=None, language='en'):
        super().__init__(parent)
        self.closed = self.clean = False
        self.close_calls = []

    def closeEvent(self, event):
        self.closed = True
        event.accept()

    def shutdown(self, timeout=3):
        self.close_calls.append(timeout)
        self.close()
        return self.clean


@pytest.fixture(scope='module')
def app():
    return QApplication.instance() or QApplication(['saved-chat-preferences'])


@pytest.fixture
def chats(app, tmp_path):
    windows, players, relays, captures, microphones, listeners = [], [], [], [], [], []
    memories, photos, loaders, gates, registry_calls = [], [], [], [], []

    def make(registry_factory=None, **options):
        def capture_factory(**kwargs):
            owner = VisionCapture(**kwargs)
            captures.append(owner)
            return owner

        def microphone_factory(seconds, **kwargs):
            owner = MicrophoneCapture(seconds, **kwargs)
            microphones.append(owner)
            return owner

        def listening_factory(**kwargs):
            owner = Listening(**kwargs)
            listeners.append(owner)
            return owner

        def memory_factory(*args):
            owner = MemoryRuntime()
            memories.append(owner)
            return owner

        def photo_factory(*args):
            owner = PhotoRuntime()
            photos.append(owner)
            return owner

        def factory():
            registry_calls.append(True)
            return registry_factory() if registry_factory is not None else Registry(Provider())

        def session_factory(_):
            return VisionSession(lambda: VisionRegistry(), capture_factory=capture_factory)

        def monitor_factory(session, **kwargs):
            return VisionMonitor(session, **kwargs, camera_inventory=lambda: (),
                                 affinity_factory=lambda *args: SimpleNamespace(applied=False))

        player = WasapiPcmPlayer(worker_factory=Worker)
        relay = AvatarPlaybackRelay(player, Proxy())
        players.append(player)
        relays.append(relay)
        window = ChatWindow(AppPaths(tmp_path), registry_factory=factory, player=player, relay=relay,
            capture_factory=microphone_factory, listening_factory=listening_factory,
            vision_session_factory=session_factory, vision_monitor_factory=monitor_factory,
            memory_runtime_factory=memory_factory, pap_runtime_factory=photo_factory, **options)
        windows.append(window)
        return window

    fixture = SimpleNamespace(make=make, windows=windows, captures=captures, microphones=microphones,
        listeners=listeners, memories=memories, photos=photos, loaders=loaders, gates=gates,
        registry_calls=registry_calls, paths=AppPaths(tmp_path))
    yield fixture
    for gate in gates:
        gate.set()
    for owner in captures:
        owner.stop()
    for owner in (*microphones, *listeners):
        owner.result, owner.stopped = (False, 'capture_cancelled'), True
    for owner in (*memories, *photos):
        owner.stopped = True
        for operation, payload, future in owner.requests:
            if not future.done():
                future.cancel()
    for owner in loaders:
        owner.clean = True
        if not owner.future.done():
            owner.future.cancel()
    for window in windows:
        for owner in window._settings_owners:
            owner.clean = True
        assert window.shutdown() or window._halted
        assert not window._worker._thread.is_alive()
        window.deleteLater()
    for relay, player in zip(relays, players):
        relay.close()
        assert player.close()
        relay.deleteLater()
        player.deleteLater()
    app.processEvents()


def test_selected_snapshot_applies_without_implicit_provider_or_monitor_work(chats):
    selected = document(voiceEnabled=True, pttEnabled=True, visionEnabled=True,
                        screenCaptureAllowed=True)
    window = chats.make(settings_document=selected)
    assert window._settings_document == selected and window._settings_pending is None
    assert window.voice_checkbox.isChecked() and window.voice_input.checkbox.isChecked()
    assert not window.hearing.enabled and not window.automation.enabled
    assert window.vision.enabled and window.vision.session is None
    assert not chats.registry_calls and not chats.captures and not chats.microphones
    assert not chats.memories and not chats.photos
    selected['preferences']['voiceEnabled'] = False
    assert window._settings_document['preferences']['voiceEnabled'] is True


def test_dependent_options_require_their_saved_feature_opt_ins(chats):
    window = chats.make(settings_document=document(handsFreeEnabled=True,
        automaticConversationEnabled=True, visionCommentaryEnabled=True))
    assert not window.hearing.checkbox.isChecked()
    assert not window.automation.checkbox.isChecked()
    assert not window.vision_commentary.checkbox.isChecked()
    assert not window.vision.button.isEnabled() and window.vision.open() is None
    assert not chats.listeners and not chats.registry_calls


def test_same_saved_snapshot_applies_to_a_new_chat_with_a_shared_policy(chats):
    policy = ProactiveConversation()
    selected = document(voiceEnabled=True, visionEnabled=True, screenCaptureAllowed=True)
    first = chats.make(settings_document=selected, conversation_policy=policy)
    second = chats.make(settings_document=selected, conversation_policy=policy)
    assert first._settings_document == second._settings_document == selected
    assert second.voice_checkbox.isChecked() and second.vision.enabled
    assert not chats.registry_calls


def test_monitor_defaults_keep_active_turn_and_capture_and_update_all_peers(chats, app):
    policy = ProactiveConversation()
    original = document(1, visionEnabled=True, screenCaptureAllowed=True)
    provider = GatedProvider()
    chats.gates.append(provider.release)
    first = chats.make(lambda: Registry(provider), settings_document=original, conversation_policy=policy)
    second = chats.make(settings_document=original, conversation_policy=policy)
    revisions = [peer._settings_revision for peer in chats.windows]
    monitor = second.vision.open()
    session = monitor.session
    assert session.set_source('screen', True, (0, 0, 64, 48))
    session.tick()
    capture = chats.captures[0]
    selection = session.selection_snapshot()
    first.input.setPlainText('hello')
    assert first.send()
    until(provider.entered.is_set, chats.windows, app)
    turn = first._active

    selected = {**original, 'version': 2,
                'vision': {'screenRegion': [4, 8, 120, 64], 'cameraFingerprint': 'f' * 64}}
    assert second.apply_vision_defaults(selected)
    for peer, revision in zip(chats.windows, revisions):
        assert peer._settings_document == selected and peer._settings_revision == revision + 1
        assert not peer._settings_waiting
    assert policy._settings_document == policy._settings_target_document == selected
    assert first._active is turn and not turn.mailbox.is_set()
    assert monitor.isVisible() and not monitor.closed
    assert session.slots['screen']['capture'] is capture and not capture.cancelled
    assert session.selection_snapshot() == selection and session.slots['screen']['selection'] == (0, 0, 64, 48)
    assert session.default_screen_region == (4, 8, 120, 64) and session.preferred_camera_fingerprint == 'f' * 64
    assert not session.set_source('webcam', True, b'fixture')

    assert not second.apply_vision_defaults(original)
    assert not first.apply_vision_defaults({**selected, 'vision': {'screenRegion': [5, 8, 120, 64]}})
    assert second.apply_vision_defaults(selected)
    assert policy._settings_document == selected and first._settings_revision == revisions[0] + 1


@pytest.mark.parametrize('change', ('permission', 'sampling', 'skipped_version'))
def test_monitor_save_with_other_changes_uses_full_settings_retirement(chats, change):
    original = document(1, visionEnabled=True, screenCaptureAllowed=True)
    window = chats.make(settings_document=original)
    monitor = window.vision.open()
    selected = {**original, 'version': 2, 'vision': {'screenRegion': [8, 3, 96, 54]}}
    if change == 'permission':
        selected['preferences'] = {'visionEnabled': True, 'screenCaptureAllowed': False}
    elif change == 'sampling':
        selected['vision']['minInferenceIntervalMs'] = 4000
    else:
        selected['version'] = 3

    assert window.apply_vision_defaults(selected)
    assert monitor.closed and not monitor.session.presence.active
    assert window._settings_document == selected
    if change == 'permission':
        assert not monitor.session.set_source('screen', True, (0, 0, 64, 48))


def test_monitor_save_waits_for_an_existing_settings_retirement(chats, app):
    original = document(1, visionEnabled=True, screenCaptureAllowed=True)
    window = chats.make(settings_document=original)
    session = window.vision.open().session
    assert session.set_source('screen', True, (0, 0, 64, 48))
    session.tick()
    capture = chats.captures[0]
    revoked = document(2)
    assert window.apply_settings(revoked) and capture.cancelled
    selected = {**revoked, 'version': 3, 'vision': {'screenRegion': [2, 3, 96, 54]}}
    assert window.apply_vision_defaults(selected)
    assert session._native_settings_pending and window._settings_pending['document'] == selected
    assert window._settings_document == original and not window.apply_vision_defaults(revoked)
    capture.stop()
    until(lambda: not window._settings_waiting, chats.windows, app)
    assert window._settings_document == selected and session.default_screen_region == (2, 3, 96, 54)
    assert window.vision.open() is None


def test_latest_snapshot_waits_for_provider_cleanup_and_restores_controls(chats, app):
    entered, release = Event(), Event()
    chats.gates.append(release)

    class HeldRegistry(Registry):
        async def aclose(self):
            entered.set()
            while not release.is_set():
                await asyncio.sleep(.002)
            self.closed = True

    provider = GatedProvider()
    chats.gates.append(provider.release)
    registry = HeldRegistry(provider)
    window = chats.make(lambda: registry, settings_document=document(0))
    window.input.setPlainText('old question')
    assert window.send()
    until(lambda: provider.entered.is_set(), chats.windows, app)
    old = window._active
    assert window.apply_settings(document(1, voiceEnabled=True))
    until(entered.is_set, chats.windows, app)
    assert old.mailbox.is_set() and getattr(old, 'invalidated', False)
    assert window._settings_document['version'] == 0 and not window.send()
    assert not window.voice_checkbox.isEnabled()
    assert window.apply_settings(document(2, pttEnabled=True))
    assert not window.apply_settings(document(1, voiceEnabled=True))
    assert not window.apply_settings(document(2, voiceEnabled=True))
    release.set()
    until(lambda: window._settings_pending is None, chats.windows, app)
    assert window._settings_document == document(2, pttEnabled=True)
    assert registry.closed and window._history == []
    assert not window.voice_checkbox.isChecked() and window.voice_checkbox.isEnabled()
    assert window.automation.checkbox.isEnabled() and window.hearing.checkbox.isEnabled()
    assert window.vision_commentary.checkbox.isEnabled() and window.send_button.isEnabled()


def test_failed_provider_cleanup_retains_the_snapshot_and_blocks_replacement(chats, app):
    provider = GatedProvider()
    chats.gates.append(provider.release)
    registry = Registry(provider, cleanup_error=True)
    window = chats.make(lambda: registry, settings_document=document(0))
    window.input.setPlainText('old question')
    assert window.send()
    until(lambda: provider.entered.is_set(), chats.windows, app)
    assert window.apply_settings(document(1, pttEnabled=True))
    until(lambda: window._halted, chats.windows, app)
    assert window._settings_pending is not None and window._settings_document['version'] == 0
    assert window._failed_mailboxes[0].retained_owners == [registry]
    assert not window.voice_input.checkbox.isChecked() and not window.send_button.isEnabled()


def test_microphone_revocation_waits_for_actual_capture_exit(chats, app):
    window = chats.make(settings_document=document(0, pttEnabled=True))
    assert window.voice_input.start()
    owner = chats.microphones[-1]
    assert window.apply_settings(document(1))
    assert owner.cancels and not owner.stopped
    assert window._settings_pending is not None and not window.voice_input.checkbox.isChecked()
    assert not window.voice_input.start() and not window.send()
    owner.result, owner.stopped = (False, 'capture_cancelled'), True
    until(lambda: window._settings_pending is None, chats.windows, app)
    assert window._settings_document['version'] == 1 and not chats.registry_calls


def test_hands_free_reconfiguration_waits_for_the_retired_listener(chats, app):
    window = chats.make(settings_document=document(0, pttEnabled=True, handsFreeEnabled=True))
    until(lambda: bool(chats.listeners), chats.windows, app)
    owner = chats.listeners[-1]
    assert window.apply_settings(document(1, pttEnabled=True, handsFreeEnabled=True))
    assert owner.cancels and len(chats.listeners) == 1 and window._settings_pending is not None
    owner.result, owner.stopped = (False, 'capture_cancelled'), True
    until(lambda: window._settings_pending is None, chats.windows, app)
    until(lambda: len(chats.listeners) == 2, chats.windows, app)
    assert chats.listeners[0].stopped and not chats.listeners[1].stopped


def test_delayed_memory_open_cannot_publish_across_reconfiguration(chats, app):
    window = chats.make(settings_document=document(0, memoryEnabled=True))
    previous = chats.memories[0]
    assert previous.requests[0][0] == 'open'
    assert window.apply_settings(document(1, memoryEnabled=True))
    assert window._settings_pending is not None and not window.memory.enabled
    previous.complete({'state': 'ready'})
    window._poll()
    assert window.memory.runtime is None and len(chats.memories) == 1
    previous.stopped = True
    until(lambda: window._settings_pending is None, chats.windows, app)
    assert len(chats.memories) == 2 and window.memory.runtime is chats.memories[1]


def test_other_chat_latest_snapshot_wins_after_delayed_local_cleanup(chats, app):
    policy = ProactiveConversation()
    first = chats.make(settings_document=document(0, memoryEnabled=True), conversation_policy=policy)
    previous = chats.memories[0]
    second = chats.make(conversation_policy=policy)
    assert first.apply_settings(document(1, voiceEnabled=True))
    assert first._settings_pending is not None
    latest = document(2, pttEnabled=True)
    assert second.apply_settings(latest) and second._settings_pending['document'] == latest
    assert first._settings_pending['document'] == latest and second._settings_document is None
    previous.complete({'state': 'ready'})
    previous.stopped = True
    until(lambda: first._settings_pending is None, chats.windows, app)
    assert first._settings_document == latest
    assert first.voice_input.checkbox.isChecked() and not first.voice_checkbox.isChecked()
    assert policy._settings_document == latest


def photo_document(paths, version):
    selected = document(version, papEnabled=True)
    selected['images'] = {'provider': 'comfyui', 'preset': 'kualitas', 'allowLan': False,
        'cardPath': str(paths.root / f'card-{version}.json'),
        'referencePath': str(paths.root / f'reference-{version}.png'),
        'workflowPath': str(paths.root / 'workflow.json'), 'mappingPath': str(paths.root / 'mapping.json'),
        'comfyuiUrl': 'http://127.0.0.1:8123', 'dailyLimit': 3, 'cooldownMs': 0, 'maxQueue': 0}
    return selected


def test_saved_photo_selection_is_lazy_and_newest_configuration_waits_cleanup(chats, app, monkeypatch):
    monkeypatch.setattr(QSystemTrayIcon, 'isSystemTrayAvailable', lambda: True)
    window = chats.make(settings_document=photo_document(chats.paths, 1), show_tray=True)
    action = window.tray.photo_action
    assert action.isEnabled() and action.text() == window.pap.checkbox.text()
    previous = chats.photos[0]
    operation, selection, _ = previous.requests[0]
    assert operation == 'configure' and selection['provider'] == 'comfyui'
    assert selection['card_path'].endswith('card-1.json') and selection['maxQueue'] == 0
    assert window.pap.dialog is None and not chats.registry_calls
    assert window.apply_settings(photo_document(chats.paths, 2))
    assert window._settings_pending is not None and not action.isEnabled()
    action.trigger()
    assert window.pap.dialog is None
    latest = photo_document(chats.paths, 3)
    latest['ui']['language'] = 'id'
    assert window.apply_settings(latest)
    previous.complete(previous.value)
    window._poll()
    assert len(chats.photos) == 1 and window.pap.runtime is None
    assert len(previous.requests) == 1  # Retirement closes the owner without another feature command.
    previous.stopped = True
    until(lambda: window._settings_pending is None, chats.windows, app)
    assert len(chats.photos) == 2
    assert chats.photos[1].requests[0][1]['card_path'].endswith('card-3.json')
    assert action.isEnabled() and action.text() == 'Foto / PAP'
    assert not chats.registry_calls


def test_unselected_photo_inputs_remain_disabled_without_opening_a_runtime(chats):
    window = chats.make(settings_document=document(papEnabled=True))
    assert not window.pap.enabled and not chats.photos
    assert 'Select a character' in window.pap.status.text()


@pytest.mark.parametrize('source,selection', [('screen', (0, 0, 64, 48)), ('webcam', b'camera')])
def test_privacy_permissions_guard_direct_temporary_and_continuous_admission(chats, source, selection):
    window = chats.make(settings_document=document(visionEnabled=True))
    monitor = window.vision.open()
    assert monitor is not None and not monitor.permitted(source)
    session = monitor.session
    assert not session.set_source(source, True, selection)
    assert session.inspect(source, selection) is None
    assert session.inspect(source, selection, monitor_id=monitor.identity) is None
    assert monitor.inspect(source) is None
    session.tick()
    assert not chats.captures


def test_shared_privacy_revocation_cancels_capture_inspection_and_inventory(chats, app):
    policy = ProactiveConversation()
    selected = document(0, visionEnabled=True, screenCaptureAllowed=True, cameraCaptureAllowed=True)
    first = chats.make(settings_document=selected, conversation_policy=policy)
    second = chats.make(settings_document=selected, conversation_policy=policy)
    left, right = first.vision.open(), second.vision.open()
    session = left.session
    assert session is right.session
    left.controls['screen']['enabled'].setChecked(True)
    session.tick()
    screen = chats.captures[-1]
    entered, release = Event(), Event()
    chats.gates.append(release)

    def inventory():
        entered.set()
        release.wait(3)
        return (('Late camera', b'private-camera'),)

    right.camera_inventory = inventory
    right._cameras()
    assert entered.wait(1)
    request = session.inspect('webcam', b'camera')
    session.tick()
    camera = chats.captures[-1]
    assert request is not None and camera is not screen
    assert first.apply_settings(document(1, visionEnabled=True))
    assert screen.cancelled and camera.cancelled and left.closed and right.closed
    assert not right.permitted('screen') and not right.permitted('webcam')
    assert not right.controls['screen']['enabled'].isEnabled()
    assert not right.refresh_cameras.isEnabled() and right.inspect('screen') is None
    assert first._settings_pending is not None
    screen.stop()
    camera.stop()
    session.tick()
    first._poll()
    assert first._settings_pending is not None  # Camera metadata discovery still owns its thread.
    release.set()
    until(lambda: first._settings_pending is None, chats.windows, app)
    assert right.cameras.count() == 0 and session.visual_snapshot() is None
    assert session.inspection_result('webcam', request).state == 'cancelled'
    assert first.apply_settings(document(2, visionEnabled=True, screenCaptureAllowed=True))
    assert right.permitted('screen') and not right.permitted('webcam')
    assert all(slot['selection'] is None for slot in session.slots.values())
    assert len(chats.captures) == 2  # Restoring permission does not start a device.


@pytest.mark.parametrize('revoked,preference', [('webcam', 'cameraCaptureAllowed'), ('screen', 'screenCaptureAllowed')])
def test_privacy_form_save_preserves_the_other_live_worker_in_both_chats(chats, revoked, preference):
    policy = ProactiveConversation()
    selected = document(1, visionEnabled=True, screenCaptureAllowed=True, cameraCaptureAllowed=True)
    first = chats.make(settings_document=selected, conversation_policy=policy, settings_window_factory=SettingsDialog)
    second = chats.make(settings_document=selected, conversation_policy=policy)
    monitor, second_monitor = first.vision.open(), second.vision.open()
    session = monitor.session
    for name, selection in (('screen', (0, 0, 64, 48)), ('webcam', b'camera')):
        assert session.set_source(name, True, selection)
    session.tick()
    workers = {name: slot['capture'] for name, slot in session.slots.items()}
    for owner in workers.values():
        owner.emit()
    session.tick()
    assert all(session.source_is_live(name) for name in workers)
    monitor.close()
    settings = first.open_settings()
    update = {**selected, 'version': 2, 'preferences': {**selected['preferences'], preference: False}}
    settings.privacy_saved.emit(update)
    settings.saved.emit(update)
    other = 'screen' if revoked == 'webcam' else 'webcam'
    assert workers[revoked].cancelled and not session.source_is_live(revoked)
    assert session.slots[other]['capture'] is workers[other] and not workers[other].cancelled
    assert session.source_is_live(other) and not second_monitor.closed and second_monitor.permitted(other)
    assert not second_monitor.permitted(revoked)
    assert all(peer._settings_document == update and not peer._settings_waiting for peer in chats.windows)


def test_privacy_save_with_skipped_version_or_other_changes_retires_all_sources(chats):
    original = document(1, visionEnabled=True, screenCaptureAllowed=True, cameraCaptureAllowed=True)
    for selected in (document(3, visionEnabled=True, screenCaptureAllowed=True),
                     document(2, visionEnabled=True, screenCaptureAllowed=True, voiceEnabled=True)):
        window = chats.make(settings_document=original)
        monitor = window.vision.open()
        assert monitor.session.set_source('screen', True, (0, 0, 64, 48))
        monitor.session.tick()
        screen = chats.captures[-1]
        assert window.apply_capture_permissions(selected)
        assert screen.cancelled and monitor.closed


def test_privacy_revocation_erases_completed_temporary_inspection(chats, app):
    window = chats.make(settings_document=document(0, visionEnabled=True, screenCaptureAllowed=True))
    session = window.vision.open().session
    request = session.inspect('screen', (0, 0, 64, 48))
    session.tick()
    capture = chats.captures[-1]
    capture.emit()
    session.tick()
    capture.stop()
    until(lambda: session.inspection_result('screen', request) is not None
          and session.inspection_result('screen', request).state == 'completed', chats.windows, app)
    assert window.apply_settings(document(1, visionEnabled=True))
    assert session.inspection_result('screen', request) is None
    assert session.sources['screen'].context() is None and session.visual_snapshot() is None


def test_settings_window_saves_and_retains_closed_owner_until_cleanup(chats):
    window = chats.make(settings_window_factory=SettingsDialog)
    owner = window.open_settings()
    assert window.open_settings() is owner
    owner.saved.emit(document(voiceEnabled=True))
    assert window.voice_checkbox.isChecked()
    owner.close()
    window._poll()
    assert owner in window._settings_owners and window.open_settings() is None
    assert not window.shutdown(timeout=0)
    owner.clean = True
    assert window.shutdown()
    assert not window._settings_owners


def test_tray_settings_and_vision_share_admission_and_cleanup(chats, monkeypatch):
    monkeypatch.setattr(QSystemTrayIcon, 'isSystemTrayAvailable', lambda: True)
    quit_requests = []
    monkeypatch.setattr(QApplication, 'quit', lambda: quit_requests.append(True))
    window = chats.make(settings_window_factory=SettingsDialog, show_tray=True)
    tray = window.tray
    assert [action.text() for action in tray.contextMenu().actions() if not action.isSeparator()] == [
        'Settings', 'Vision monitor', 'Photos / PAP', 'Mute microphone', 'Exit']

    loader = SettingsLoader(window.paths)
    chats.loaders.append(loader)
    assert window.load_saved_settings(lambda paths: loader)
    assert not tray.settings_action.isEnabled() and not tray.vision_action.isEnabled()
    tray.settings_action.trigger()
    tray.vision_action.trigger()
    assert window.settings_window is None and window.vision.session is None
    initial = document()
    initial['ui']['language'] = 'id'
    loader.future.set_result({'document': initial})
    loader.clean = True
    window._poll()
    assert tray.settings_action.text() == 'Pengaturan' and tray.settings_action.isEnabled()
    assert tray.vision_action.text() == 'Monitor penglihatan' and not tray.vision_action.isEnabled()
    assert tray.exit_action.text() == 'Keluar'

    tray.settings_action.trigger()
    settings = window.settings_window
    assert settings.isVisible()
    settings.showMinimized()
    tray.settings_action.trigger()
    assert window._settings_owners == [settings] and not settings.isMinimized()
    settings.saved.emit(document(2, visionEnabled=True, screenCaptureAllowed=True))
    assert tray.vision_action.isEnabled()
    tray.vision_action.trigger()
    monitor, = window.vision.monitors
    assert monitor.isVisible() and monitor.permitted('screen') and not monitor.permitted('webcam')
    assert not chats.captures and not chats.registry_calls
    monitor.controls['screen']['enabled'].setChecked(True)
    monitor.session.tick()
    capture, = chats.captures

    settings.clean = True
    tray.exit_action.trigger()
    assert len(quit_requests) == 1 and settings.closed and monitor.closed
    assert not tray.isVisible() and not tray.exit_action.isEnabled()
    assert capture.cancelled
    capture.stop()
    assert window.shutdown() and not window._worker._thread.is_alive()


def test_mute_tray_action_and_shortcut_share_capture_gate(chats, monkeypatch):
    monkeypatch.setattr(QSystemTrayIcon, 'isSystemTrayAvailable', lambda: True)
    commands = {}
    closed = []
    shortcut = SimpleNamespace(label=lambda key: 'Ctrl+Alt+Shift+M', close=lambda: closed.append(True))

    def register(app, callbacks, *, data_root):
        assert data_root == chats.paths.root
        commands.update(callbacks)
        return shortcut

    monkeypatch.setattr('amika.desktop.shortcuts.register_desktop_shortcuts', register)
    window = chats.make(show_tray=True)
    tray = window.tray
    microphone = window.voice_input
    assert tray.microphone_action.text().endswith('\tCtrl+Alt+Shift+M')
    microphone.checkbox.setChecked(True)
    assert microphone.start()
    capture = chats.microphones[-1]
    commands['microphone']()
    assert window.microphone_muted and tray.microphone_action.isChecked() and capture.cancels == 1
    assert microphone.checkbox.isChecked() and not microphone.start()
    capture.result, capture.stopped = (False, 'capture_cancelled'), True
    window._poll()
    window.hearing.checkbox.setChecked(True)
    window._poll()
    assert not window.hearing.enabled and not chats.listeners
    tray.microphone_action.trigger()
    window._poll()
    listener, = chats.listeners
    assert not window.microphone_muted and window.hearing.enabled
    commands['microphone']()
    assert window.microphone_muted and listener.cancels == 1
    assert window.hearing.checkbox.isChecked() and not chats.registry_calls
    listener.result, listener.stopped = (False, 'capture_cancelled'), True
    assert window.shutdown() and closed == [True]


def test_explicit_startup_load_blocks_work_and_waits_for_loader_cleanup(chats):
    window = chats.make()
    loader = SettingsLoader(window.paths)
    chats.loaders.append(loader)
    assert window.load_saved_settings(lambda paths: loader)
    assert not window.load_saved_settings(lambda paths: loader)
    assert not window.send_button.isEnabled() and window.open_settings() is None
    assert not chats.registry_calls
    selected = document(voiceEnabled=True, visionEnabled=True, screenCaptureAllowed=True)
    loader.future.set_result({'document': selected})
    window._poll()
    assert window._settings_pending is not None and window._settings_document is None
    assert window._settings_load_runtime is loader and not window.voice_checkbox.isChecked()
    assert loader.close_calls and all(timeout == 0 for timeout in loader.close_calls)
    loader.clean = True
    window._poll()
    assert window._settings_load_runtime is None and window._settings_document == selected
    assert window.voice_checkbox.isChecked() and window.send_button.isEnabled()
    assert not chats.registry_calls and not chats.captures


def test_late_startup_load_is_rejected_after_a_newer_saved_snapshot(chats):
    window = chats.make()
    loader = SettingsLoader(window.paths)
    chats.loaders.append(loader)
    assert window.load_saved_settings(lambda paths: loader)
    assert window.apply_settings(document(2, pttEnabled=True))
    loader.future.set_result({'document': document(1, voiceEnabled=True)})
    loader.clean = True
    window._poll()
    assert window._settings_document == document(2, pttEnabled=True)
    assert window.voice_input.checkbox.isChecked() and not window.voice_checkbox.isChecked()


def test_startup_load_failure_is_sanitized_and_can_retry_after_owner_closes(chats):
    window = chats.make()
    loader = SettingsLoader(window.paths)
    chats.loaders.append(loader)
    assert window.load_saved_settings(lambda paths: loader)
    loader.future.set_exception(RuntimeError('private-key-and-provider-address'))
    window._poll()
    assert window._settings_load_runtime is loader and 'private' not in window.status.text()
    assert not window.send_button.isEnabled()
    loader.clean = True
    window._poll()
    assert window._settings_load_runtime is None and window.send_button.isEnabled()
    replacement = SettingsLoader(window.paths)
    chats.loaders.append(replacement)
    assert window.load_saved_settings(lambda paths: replacement)


def test_shutdown_retains_pending_loader_and_discards_its_late_snapshot(chats):
    window = chats.make()
    loader = SettingsLoader(window.paths)
    chats.loaders.append(loader)
    assert window.load_saved_settings(lambda paths: loader)
    assert not window.shutdown(timeout=0) and window._settings_load_runtime is loader
    loader.future.set_result({'document': document(voiceEnabled=True)})
    loader.clean = True
    assert window.shutdown()
    assert window._settings_document is None and not window.voice_checkbox.isChecked()


def test_real_startup_loader_reads_selected_storage_off_the_gui_thread(chats, app):
    from amika.settings.runtime import SettingsRuntime
    from amika.settings.service import SettingsService

    selected = SettingsService(chats.paths).save_form('privacy',
        {'preferences': {'screenCaptureAllowed': True}}, 0)
    gui_thread, storage_threads = get_ident(), []

    class ObservedService(SettingsService):
        def __init__(self, paths):
            storage_threads.append(get_ident())
            super().__init__(paths)

        def read(self):
            storage_threads.append(get_ident())
            return super().read()

    window = chats.make()
    assert storage_threads == [] and not chats.registry_calls
    assert window.load_saved_settings(lambda paths: SettingsRuntime(paths, service_factory=ObservedService))
    until(lambda: window._settings_document is not None and not window._settings_waiting, chats.windows, app)
    assert window._settings_document == selected and not window.voice_checkbox.isChecked()
    assert storage_threads and all(thread != gui_thread for thread in storage_threads)
    assert window.language == 'id' and window.voice_input.checkbox.text() == 'Mikrofon'
    assert not chats.registry_calls and not chats.microphones and not chats.captures


def test_idle_peer_receives_the_latest_shared_snapshot(chats):
    policy = ProactiveConversation()
    original = document(1)
    first = chats.make(settings_document=original, conversation_policy=policy)
    second = chats.make(settings_document=original, conversation_policy=policy)
    latest = document(2, voiceEnabled=True)
    assert first.apply_settings(latest)
    second._poll()
    assert first._settings_document == second._settings_document == latest
    assert first.voice_checkbox.isChecked() and second.voice_checkbox.isChecked()
    assert not chats.registry_calls


def test_new_peer_observes_an_already_accepted_shared_snapshot(chats):
    policy = ProactiveConversation()
    selected = document(2, pttEnabled=True)
    first = chats.make(settings_document=selected, conversation_policy=policy)
    second = chats.make(conversation_policy=policy)
    assert second._settings_document is None
    second._poll()
    assert first._settings_document == second._settings_document == selected
    assert second.voice_input.checkbox.isChecked() and not chats.microphones


def complete_memory_owners(chats):
    for owner in chats.memories:
        owner.complete({'state': 'ready'})
    for window in chats.windows:
        window.memory.tick()


def test_newer_pending_snapshot_rejects_older_privacy_and_fences_a_new_peer(chats, app):
    policy = ProactiveConversation()
    original = document(1, memoryEnabled=True, visionEnabled=True, screenCaptureAllowed=True)
    first = chats.make(settings_document=original, conversation_policy=policy)
    second = chats.make(settings_document=original, conversation_policy=policy)
    complete_memory_owners(chats)
    held, other = chats.memories
    other.stopped = True
    session = first.vision.open().session
    newest = document(3, visionEnabled=True)
    assert first.apply_settings(newest)
    assert policy._settings_target_document == newest
    assert policy._settings_document == original and first._settings_pending is not None
    assert not second.apply_settings(document(2, visionEnabled=True, screenCaptureAllowed=True))
    assert second._settings_pending['document'] == newest
    assert not session.set_source('screen', True, (0, 0, 64, 48))
    assert session.inspect('screen', (0, 0, 64, 48)) is None
    third = chats.make(conversation_policy=policy)
    third._poll()
    assert third._settings_pending['document'] == newest and not third.voice_checkbox.isChecked()
    assert third.vision.open() is None and not chats.captures
    held.stopped = True
    until(lambda: all(window._settings_pending is None for window in chats.windows), chats.windows, app)
    assert all(window._settings_document == newest for window in chats.windows)
    assert not session.set_source('screen', True, (0, 0, 64, 48))
    assert not first.apply_settings(original) and not chats.captures


def test_newer_allowed_privacy_waits_for_every_retained_peer_owner(chats, app):
    policy = ProactiveConversation()
    original = document(1, memoryEnabled=True, visionEnabled=True, screenCaptureAllowed=True)
    first = chats.make(settings_document=original, conversation_policy=policy)
    second = chats.make(settings_document=original, conversation_policy=policy)
    complete_memory_owners(chats)
    held, other = chats.memories
    other.stopped = True
    session = first.vision.open().session
    newest = document(3, visionEnabled=True, screenCaptureAllowed=True)
    assert first.apply_settings(newest)
    second._poll()
    assert all(window._settings_pending is not None for window in chats.windows)
    assert policy._native_allowed_sources == frozenset()
    assert session.inspect('screen', (0, 0, 64, 48)) is None and not chats.captures
    held.stopped = True
    until(lambda: all(window._settings_pending is None for window in chats.windows), chats.windows, app)
    assert policy._native_allowed_sources == frozenset(('screen',))
    assert all(window._settings_document == newest for window in chats.windows)
    assert not chats.captures
    monitor = second.vision.open()
    monitor.controls['screen']['enabled'].setChecked(True)
    session.tick()
    assert len(chats.captures) == 1


def test_closed_peer_is_retained_until_its_actual_owner_cleanup(chats, app):
    policy = ProactiveConversation()
    original = document(1, memoryEnabled=True)
    first = chats.make(settings_document=original, conversation_policy=policy)
    second = chats.make(settings_document=original, conversation_policy=policy)
    complete_memory_owners(chats)
    current, held = chats.memories
    current.stopped = True
    second.close()
    newest = document(2, visionEnabled=True, screenCaptureAllowed=True)
    assert first.apply_settings(newest)
    until(lambda: second._worker_closed, chats.windows, app)
    assert second in policy._settings_retired_peers and second in policy._settings_peers
    assert first._settings_pending is not None and policy._native_allowed_sources == frozenset()
    held.stopped = True
    until(lambda: first._settings_pending is None, chats.windows, app)
    assert second not in policy._settings_retired_peers and second not in policy._settings_peers
    assert first._settings_document == newest
    third = chats.make(settings_document=newest, conversation_policy=policy)
    assert third.shutdown()
    assert first.apply_settings(document(3))
    assert first._settings_pending is None and third not in policy._settings_peers


def test_shared_commit_marks_all_peers_before_enabling_new_hearing(chats, app):
    policy = ProactiveConversation()
    original = document(1, memoryEnabled=True)
    first = chats.make(settings_document=original, conversation_policy=policy)
    second = chats.make(settings_document=original, conversation_policy=policy)
    complete_memory_owners(chats)
    held, other = chats.memories
    other.stopped = True
    newest = document(2, pttEnabled=True, handsFreeEnabled=True)
    assert first.apply_settings(newest)
    second._poll()
    assert not chats.listeners and first._settings_pending is not None
    held.stopped = True
    until(lambda: all(window._settings_pending is None for window in chats.windows), chats.windows, app)
    assert first._settings_document == second._settings_document == newest
    until(lambda: bool(chats.listeners), chats.windows, app)
    assert all(window.hearing.checkbox.isChecked() for window in chats.windows)


def test_retirement_signal_cannot_admit_a_sibling_command(chats):
    policy = ProactiveConversation()
    original = document(1, voiceEnabled=True)
    first = chats.make(settings_document=original, conversation_policy=policy)
    second = chats.make(settings_document=original, conversation_policy=policy)
    second.input.setPlainText('Reentrant fixture command')
    attempts = []

    def reenter(enabled):
        if not enabled:
            attempts.append((second._settings_waiting, second._settings_pending['document']['version'], second.send()))

    first.voice_checkbox.toggled.connect(reenter)
    assert first.apply_settings(document(2))
    assert attempts == [(True, 2, False)]
    assert second.active_turn is None and not chats.registry_calls


def test_retirement_signal_fences_direct_capture_inventory_and_microphone(chats):
    policy = ProactiveConversation()
    original = document(1, voiceEnabled=True, pttEnabled=True, visionEnabled=True,
                        screenCaptureAllowed=True, cameraCaptureAllowed=True)
    first = chats.make(settings_document=original, conversation_policy=policy)
    second = chats.make(settings_document=original, conversation_policy=policy)
    monitor = second.vision.open()
    session, inventories, attempts = monitor.session, [], []
    monitor.camera_inventory = lambda: inventories.append(True) or ()

    def reenter(enabled):
        if not enabled:
            attempts.append((monitor.permitted('screen'), second.voice_input.start(),
                session.set_source('screen', True, (0, 0, 64, 48)), session.inspect('webcam', b'camera')))
            monitor.controls['screen']['enabled'].setChecked(True)
            monitor._cameras()
            second.hearing.checkbox.setChecked(True)
            second.hearing.tick()
            second.automation.checkbox.setChecked(True)
            second.automation.tick()
            session.tick()

    first.voice_checkbox.toggled.connect(reenter)
    assert first.apply_settings(document(2, visionEnabled=True))
    assert attempts == [(False, False, False, None)]
    assert not chats.captures and not chats.microphones and not chats.listeners
    assert not inventories and not chats.registry_calls


def test_retirement_signal_fences_sibling_photo_memory_and_commentary(chats):
    policy = ProactiveConversation()
    original = photo_document(chats.paths, 1)
    original['preferences'].update(voiceEnabled=True, memoryEnabled=True, visionEnabled=True,
                                   visionCommentaryEnabled=True, screenCaptureAllowed=True)
    first = chats.make(settings_document=original, conversation_policy=policy)
    second = chats.make(settings_document=original, conversation_policy=policy)
    complete_memory_owners(chats)
    for owner in chats.photos:
        owner.complete(owner.value)
    for window in chats.windows:
        window.pap.tick()
    assert second.pap.ready and second.memory.ready and second.vision_commentary.enabled
    photo, memory = chats.photos[-1], chats.memories[-1]
    counts = len(photo.requests), len(memory.requests)
    attempts = []

    def reenter(enabled):
        if not enabled:
            attempts.append((second.pap.request('pap fixture'), second.memory._submit('export'),
                             second.vision_commentary.enabled))
            second.vision_commentary.tick()

    first.voice_checkbox.toggled.connect(reenter)
    assert first.apply_settings(document(2))
    assert attempts == [(False, False, False)]
    assert (len(photo.requests), len(memory.requests)) == counts
    assert second.vision_commentary._job is None and not chats.registry_calls


@pytest.mark.parametrize('queued_frame', [False, True])
def test_reentrant_session_tick_cannot_start_an_existing_source_or_queued_frame(chats, app, queued_frame):
    policy = ProactiveConversation()
    original = document(1, voiceEnabled=True, visionEnabled=True, screenCaptureAllowed=True)
    first = chats.make(settings_document=original, conversation_policy=policy)
    second = chats.make(settings_document=original, conversation_policy=policy)
    session = second.vision.open().session
    provider_calls = []
    session.registry_factory = lambda: provider_calls.append(True) or VisionRegistry()
    assert session.set_continuous_vision(True)
    assert session.set_source('screen', True, (0, 0, 64, 48))
    if queued_frame:
        session.tick()
        chats.captures[-1].emit()
    capture_count = len(chats.captures)
    attempts = []

    def reenter(enabled):
        if not enabled:
            session.tick()
            attempts.append((session._native_settings_pending, len(chats.captures), len(provider_calls)))

    first.voice_checkbox.toggled.connect(reenter)
    assert first.apply_settings(document(2, visionEnabled=True))
    assert attempts == [(True, capture_count, 0)]
    for owner in chats.captures:
        owner.stop()
    until(lambda: all(window._settings_pending is None for window in chats.windows), chats.windows, app)
    assert len(chats.captures) == capture_count and not provider_calls


def test_completed_inspection_is_private_during_retirement_signal(chats, app):
    window = chats.make(settings_document=document(1, voiceEnabled=True, visionEnabled=True,
                                                  screenCaptureAllowed=True))
    session = window.vision.open().session
    request = session.inspect('screen', (0, 0, 64, 48))
    session.tick()
    capture = chats.captures[-1]
    capture.emit()
    session.tick()
    capture.stop()
    until(lambda: session.inspection_result('screen', request) is not None
          and session.inspection_result('screen', request).state == 'completed', chats.windows, app)
    observed = []
    window.voice_checkbox.toggled.connect(lambda enabled: observed.append(
        (session._native_settings_pending, session.inspection_result('screen', request), session.context()))
        if not enabled else None)
    assert window.apply_settings(document(2, visionEnabled=True))
    assert observed == [(True, None, '')]
    assert session.inspection_result('screen', request) is None


def test_reentrant_peer_poll_cannot_commit_a_delivered_old_turn(chats):
    policy = ProactiveConversation()
    original = document(1, voiceEnabled=True)
    first = chats.make(settings_document=original, conversation_policy=policy)
    provider = Provider([{'type': 'text', 'delta': 'old completed fixture'}, {'type': 'done'}])
    second = chats.make(lambda: Registry(provider), settings_document=original, conversation_policy=policy)
    second.input.setPlainText('old fixture request')
    assert second.send()
    old = second._active
    deadline = time.monotonic() + 3
    while not old.future.done():
        assert time.monotonic() < deadline
        time.sleep(.002)
    old.future.result()
    update = old.mailbox.drain()
    assert update is not None and second._accept(update)
    assert old.mailbox._terminal_delivered and second._history == []
    observed = []

    def reenter(enabled):
        if not enabled:
            observed.append((getattr(old, 'invalidated', False), old.mailbox.voice_cancellation.is_set()))
            second._poll()

    first.voice_checkbox.toggled.connect(reenter)
    assert first.apply_settings(document(2))
    assert observed == [(True, True)]
    assert second._history == [] and old.mailbox.playback_evidence == []


def test_reentrant_newer_settings_save_waits_for_all_retirement_signals(chats):
    policy = ProactiveConversation()
    original = document(1, voiceEnabled=True)
    first = chats.make(settings_document=original, conversation_policy=policy)
    second = chats.make(settings_document=original, conversation_policy=policy)
    newer = document(3, pttEnabled=True)
    attempts = []

    def reenter(enabled):
        if not enabled:
            assert second.apply_settings(newer)
            attempts.append((first._settings_document['version'], second._settings_document['version']))

    first.voice_checkbox.toggled.connect(reenter)
    assert first.apply_settings(document(2))
    assert attempts == [(1, 1)]
    assert first._settings_document == second._settings_document == newer
    assert first.voice_input.checkbox.isChecked() and second.voice_input.checkbox.isChecked()
    assert not chats.microphones and not chats.registry_calls


def test_new_peer_is_fenced_before_its_first_poll_with_an_older_supplied_snapshot(chats):
    policy = ProactiveConversation()
    original = document(1, memoryEnabled=True)
    first = chats.make(settings_document=original, conversation_policy=policy)
    complete_memory_owners(chats)
    assert first.apply_settings(document(3))
    assert first._settings_pending is not None
    second = chats.make(settings_document=original, conversation_policy=policy)
    second.input.setPlainText('too early fixture')
    assert second._settings_waiting and not second.send_button.isEnabled()
    assert not second.send() and not second.voice_input.start()
    assert second.vision.open() is None and not second.pap.request('pap fixture')
    assert second._settings_document is None and not chats.registry_calls
