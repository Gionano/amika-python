"""Native monitor controls and shared chat lifetime with fixture devices only."""

import os
from threading import Event
from types import SimpleNamespace

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

import pytest
from PySide6.QtCore import QEvent
from PySide6.QtWidgets import QApplication, QPushButton

from amika.conversation.proactive import ProactiveConversation
from amika.core.paths import AppPaths
from amika.settings.schema import empty_settings
from amika.settings.service import SettingsService
from amika.ui.chat_window import ChatWindow
from amika.ui.vision_monitor import VisionMonitor, _preview
from amika.vision.camera_inventory import camera_fingerprint
from amika.vision.session import VisionSession
from test_vision_session import Capture, Clock, until
from test_vision_capture_service import Registry, jpeg


@pytest.fixture(scope='module')
def app():
    return QApplication.instance() or QApplication(['vision-monitor-tests'])


@pytest.fixture
def chats(app, tmp_path):
    windows, captures, inventories, registries, clocks = [], [], [], [], []
    policy = ProactiveConversation()
    def capture_factory(**kwargs):
        value = Capture(**kwargs)
        captures.append(value)
        return value
    def inventory():
        inventories.append(True)
        return (('Fixture camera', b'fixture-camera'),)
    def session_factory(factory):
        clock = Clock()
        clocks.append(clock)
        return VisionSession(factory, capture_factory=capture_factory, clock=clock)
    def monitor_factory(session, **kwargs):
        return VisionMonitor(session, **kwargs, camera_inventory=inventory,
            affinity_factory=lambda *args: SimpleNamespace(applied=False))
    def make(registry=Registry, *, language='en'):
        def registry_factory():
            value = registry()
            registries.append(value)
            return value
        window = ChatWindow(AppPaths(tmp_path), language=language, registry_factory=registry_factory,
            conversation_policy=policy, vision_session_factory=session_factory,
            vision_monitor_factory=monitor_factory)
        windows.append(window)
        return window
    yield make, captures, inventories, registries, clocks
    for owner in captures:
        owner.stop()
    for window in windows:
        assert window.shutdown() or window.vision.session is not None and window.vision.session.halted
        window.deleteLater()
    app.processEvents()


def test_chat_and_monitor_opening_are_lazy(chats, app):
    make, captures, inventories, registries, _ = chats
    window = make()
    assert window.vision.session is None and not captures and not registries
    monitor = window.vision.open()
    app.processEvents()
    assert monitor.session.presence.active
    assert not captures and not inventories and not registries
    assert not any(control['enabled'].isChecked() for control in monitor.controls.values())
    assert not monitor.continuous_vision.isChecked()
    assert 'unavailable' in monitor.affinity_label.text()


def test_saved_region_and_analysis_apply_after_retirement_with_capture_off(chats, app):
    make, captures, inventories, registries, clocks = chats
    window = make()
    initial = empty_settings()
    initial.update(preferences={'visionEnabled': True, 'screenCaptureAllowed': True, 'cameraCaptureAllowed': True},
                   vision={'screenRegion': [-1920, 120, 320, 200]})
    assert window.apply_settings(initial)
    monitor = window.vision.open()
    assert monitor.selection('screen') == (-1920, 120, 320, 200)
    assert not captures and not inventories and not registries
    monitor.controls['screen']['enabled'].setChecked(True)
    session = monitor.session
    session.tick()
    assert captures[0].kwargs['selection'] == (-1920, 120, 320, 200)

    saved = {**initial, 'version': 1, 'vision': {'screenRegion': [-1800, 0, 640, 360],
        'freshnessMs': 2500, 'minInferenceIntervalMs': 6500, 'screenChangeThreshold': 6.5,
        'webcamChangeThreshold': 7.5, 'screenMaxWidth': 800, 'screenJpegQuality': 65,
        'webcamJpegQuality': 50}}
    assert window.apply_settings(saved)
    assert captures[0].cancelled and monitor.closed and window.vision.open() is None
    assert session.sources['screen'].freshness_ms == 5000
    captures[0].stop()
    until(app, session, lambda: window._settings_pending is None)
    assert session.sources['screen'].min_inference_interval_ms == 6500
    assert session.sources['screen'].change_threshold == 6.5
    assert session.sources['webcam'].change_threshold == 7.5
    reopened = window.vision.open()
    assert reopened.selection('screen') == (-1800, 0, 640, 360)
    assert not any(control['enabled'].isChecked() for control in reopened.controls.values())
    assert len(captures) == 1 and not inventories and not registries
    reopened.controls['screen']['enabled'].setChecked(True)
    session.tick()
    assert captures[1].kwargs['selection'] == (-1800, 0, 640, 360)
    assert (captures[1].kwargs['jpeg_width'], captures[1].kwargs['jpeg_quality']) == (800, 65)
    frame = captures[1].emit()
    clocks[0].now += 2500
    assert session.sources['screen'].is_fresh(frame)
    clocks[0].now += 1
    assert not session.sources['screen'].is_fresh(frame)
    assert session.inspect('webcam', b'fixture-camera') is not None
    session.tick()
    assert (captures[2].kwargs['jpeg_width'], captures[2].kwargs['jpeg_quality']) == (1280, 50)


def test_camera_enumeration_is_explicit_and_does_not_capture(chats):
    make, captures, inventories, registries, _ = chats
    monitor = make().vision.open()
    monitor._cameras()
    until(QApplication.instance(), monitor.session, lambda: monitor.cameras.count() == 1)
    monitor.tick()
    assert inventories == [True] and monitor.cameras.currentData() == b'fixture-camera'
    assert not captures and not registries
    monitor.controls['webcam']['enabled'].setChecked(True)
    monitor.session.tick()
    assert captures[0].kwargs['selection'] == b'fixture-camera'


def _saved_monitor_settings(window, *, language='en', allow_camera=True):
    settings = SettingsService(window.paths)
    document = settings.store.update(0, lambda current: {
        **current, 'ui': {'language': language},
        'profiles': {'fixture': {'adapter': 'openaiCompatible', 'baseUrl': 'https://fixture.invalid/v1',
                                 'flags': {'supportsImages': True}}},
        'slots': {'vision': {'profile': 'fixture', 'model': 'fixture'}},
        'preferences': {'visionEnabled': True, 'screenCaptureAllowed': True,
                        'cameraCaptureAllowed': allow_camera},
        'vision': {'cameraFingerprint': camera_fingerprint(b'camera-a'),
                   'screenRegion': [-30, 8, 320, 240], 'webcamJpegQuality': 61},
    })
    assert window.apply_settings(document)
    return settings, document


def _monitor_button(monitor, text):
    matches = [button for button in monitor.findChildren(QPushButton)
               if button.text().replace('&', '') == text]
    assert len(matches) == 1, f'Expected one {text} button'
    return matches[0]


@pytest.mark.parametrize('language,apply_label,close_label', [
    ('en', 'Apply', 'Close'), ('id', 'Terapkan', None),
])
def test_apply_saves_chosen_camera_and_region_and_close_discards_later_edits(
        chats, app, language, apply_label, close_label):
    make, captures, _, registries, _ = chats
    chat = make()
    settings, original = _saved_monitor_settings(chat, language=language)
    chat.show()
    monitor = chat.vision.open()

    def discover(panel):
        panel.camera_inventory = lambda: (('Camera', b'camera-a'), ('Camera', b'camera-b'))
        panel.refresh_cameras.click()
        until(app, panel.session, lambda: panel.cameras.count() == 2)

    discover(monitor)
    monitor.cameras.setCurrentIndex(1)
    monitor.region[0].setValue(-145)
    assert settings.read() == original
    apply = _monitor_button(monitor, apply_label)
    assert apply.isEnabled()
    apply.click()
    until(app, monitor.session,
          lambda: chat._settings_document['version'] == original['version'] + 1)
    expected = {**original, 'version': original['version'] + 1, 'vision': {
        **original['vision'], 'screenRegion': [-145, 8, 320, 240],
        'cameraFingerprint': camera_fingerprint(b'camera-b'),
    }}
    assert settings.read() == expected
    assert monitor.isVisible() and not monitor.closed
    assert not any(control['enabled'].isChecked() for control in monitor.controls.values())

    monitor.cameras.setCurrentIndex(0)
    monitor.region[0].setValue(90)
    if close_label:
        _monitor_button(monitor, close_label).click()
    else:
        monitor.close()
    app.processEvents()
    assert monitor.closed and not monitor.session.presence.active
    assert chat.isVisible() and not chat._closing and settings.read() == expected
    reopened = chat.vision.open()
    assert reopened.selection('screen') == (-145, 8, 320, 240)
    assert reopened.cameras.count() == 0
    discover(reopened)
    assert reopened.selection('webcam') == b'camera-b'
    assert not captures and not registries


@pytest.mark.parametrize('allow_camera', [True, False])
def test_applying_region_preserves_unresolved_or_disallowed_camera(chats, app, allow_camera):
    make, captures, inventories, registries, _ = chats
    chat = make()
    settings, original = _saved_monitor_settings(chat, allow_camera=allow_camera)
    monitor = chat.vision.open()
    if allow_camera:
        monitor.refresh_cameras.click()
        until(app, monitor.session, lambda: monitor.inventory is None)
    assert monitor.selection('webcam') is None
    monitor.region[1].setValue(42)
    _monitor_button(monitor, 'Apply').click()
    until(app, monitor.session,
          lambda: chat._settings_document['version'] == original['version'] + 1)
    saved = settings.read()
    assert saved['vision'] == {**original['vision'], 'screenRegion': [-30, 42, 320, 240]}
    assert saved['preferences'] == original['preferences']
    assert len(inventories) == int(allow_camera)
    assert not captures and not registries


def test_apply_survives_immediate_close_and_reopen_during_disk_write(chats, app, monkeypatch):
    make, captures, _, registries, _ = chats
    chat = make()
    settings, original = _saved_monitor_settings(chat)
    chat.show()
    monitor = chat.vision.open()
    entered, release = Event(), Event()
    save_form = SettingsService.save_form

    def held_save(service, step, values, version):
        entered.set()
        assert release.wait(5)
        return save_form(service, step, values, version)

    monkeypatch.setattr(SettingsService, 'save_form', held_save)
    monitor.region[2].setValue(450)
    monitor.apply_button.click()
    try:
        assert entered.wait(2)
        monitor.close_button.click()
        reopened = chat.vision.open()
        app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        assert reopened.isVisible() and chat.isVisible() and not chat._closing
        assert settings.read() == original
    finally:
        release.set()
    until(app, reopened.session, lambda: reopened.selection('screen') == (-30, 8, 450, 240))
    saved = settings.read()
    assert saved['version'] == original['version'] + 1 and chat._settings_document == saved
    assert saved['vision'] == {**original['vision'], 'screenRegion': [-30, 8, 450, 240]}
    assert not captures and not registries


def test_conflicting_monitor_drafts_preserve_first_apply(chats, app):
    make, captures, _, registries, _ = chats
    chat = make()
    settings, original = _saved_monitor_settings(chat)
    first, second = chat.vision.open(), chat.vision.open()
    first.region[0].setValue(-50)
    second.region[0].setValue(-90)
    first.apply_button.click()
    until(app, first.session, lambda: chat._settings_document['version'] > original['version'])
    first_save = settings.read()
    assert first_save['vision']['screenRegion'] == [-50, 8, 320, 240]
    assert second.selection('screen') == (-90, 8, 320, 240)
    second.apply_button.click()
    until(app, second.session, lambda: 'Reopen' in second.save_status.text())
    assert settings.read() == first_save and chat._settings_document == first_save
    assert not second.apply_button.isEnabled() and second.isVisible()
    second.close()
    assert chat.vision.open().selection('screen') == (-50, 8, 320, 240)
    assert not captures and not registries


def test_failed_monitor_write_preserves_draft_for_retry(chats, app, monkeypatch):
    make, _, _, _, _ = chats
    chat = make()
    settings, original = _saved_monitor_settings(chat)
    monitor = chat.vision.open()
    monitor.region[3].setValue(300)

    def fail_save(*args):
        raise OSError('fixture write failure')

    with monkeypatch.context() as patch:
        patch.setattr(SettingsService, 'save_form', fail_save)
        monitor.apply_button.click()
        until(app, monitor.session, lambda: 'retry' in monitor.save_status.text().lower())
        assert settings.read() == original and chat._settings_document == original
        assert monitor.selection('screen') == (-30, 8, 320, 300) and monitor.apply_button.isEnabled()
    monitor.apply_button.click()
    until(app, monitor.session, lambda: chat._settings_document['version'] > original['version'])
    assert settings.read()['vision']['screenRegion'] == [-30, 8, 320, 300]


@pytest.mark.parametrize('present', [True, False])
def test_monitor_resolves_saved_camera_only_on_explicit_discovery(chats, app, present):
    make, captures, inventories, registries, _ = chats
    window = make()
    preferred = b'preferred-fixture'
    settings = empty_settings()
    settings['ui']['language'] = 'en'
    settings.update(preferences={'visionEnabled': True, 'cameraCaptureAllowed': True},
                    vision={'cameraFingerprint': camera_fingerprint(preferred)})
    assert window.apply_settings(settings)
    monitor = window.vision.open()

    def inventory():
        inventories.append(True)
        return (('Camera', b'different-fixture'), ('Camera', preferred)) if present else (
            ('Camera', b'different-fixture'),)

    monitor.camera_inventory = inventory
    camera = monitor.controls['webcam']
    assert not inventories and monitor.cameras.count() == 0 and not camera['inspect'].isEnabled()
    monitor._cameras()
    until(app, monitor.session, lambda: monitor.inventory is None)
    monitor.refresh()
    assert inventories == [True] and not captures and not registries
    assert not camera['enabled'].isChecked()
    if present:
        assert monitor.selection('webcam') == preferred
    else:
        assert monitor.selection('webcam') is None and 'unavailable' in monitor.cameras.placeholderText()
        assert not camera['inspect'].isEnabled() and monitor.inspect('webcam') is None
        monitor.cameras.setCurrentIndex(0)
    assert camera['enabled'].isEnabled()
    camera['enabled'].setChecked(True)
    monitor.session.tick()
    assert captures[0].kwargs['selection'] == (preferred if present else b'different-fixture')


@pytest.mark.parametrize('sources', [('webcam',), ('screen',), ('screen', 'webcam')])
@pytest.mark.parametrize('close_with_button', [True, False], ids=['Tutup', 'window-X'])
def test_live_sources_survive_last_monitor_close_and_reopen(chats, app, sources, close_with_button):
    make, captures, inventories, registries, _ = chats
    chat = make(language='id' if close_with_button else 'en')
    chat.show()
    monitor = chat.vision.open()
    session = monitor.session
    active_labels = ({'webcam': 'Kamera aktif', 'screen': 'Layar aktif'} if close_with_button
                     else {'webcam': 'Camera active', 'screen': 'Screen active'})
    for name in sources:
        monitor.controls[name]['enabled'].click()
    until(app, session, lambda: len(captures) == len(sources))
    owners = {capture.source: capture for capture in captures}
    assert set(owners) == set(sources)
    monitor.refresh()
    for name, owner in owners.items():
        assert not session.source_is_live(name)
        assert active_labels[name] not in monitor.statuses[name].text()
        owner.emit()
    session.tick()
    monitor.refresh()
    for name in sources:
        assert session.source_is_live(name)
        assert active_labels[name] in monitor.statuses[name].text()
        assert not monitor.previews[name].pixmap().isNull()
        assert session.slots[name]['job'] is None

    if close_with_button:
        assert monitor.close_button.text() == 'Tutup'
        monitor.close_button.click()
    else:
        monitor.close()
    assert not session.presence.active and chat.isVisible() and not chat._closing
    for name, owner in owners.items():
        assert monitor.previews[name].pixmap().isNull()
        assert not owner.cancelled
        owner.emit(level=100)
    session.tick()
    reopened = chat.vision.open()
    assert reopened.session is session and not reopened.continuous_vision.isChecked()
    assert len(captures) == len(sources) and len(inventories) == int('webcam' in sources)
    for name, control in reopened.controls.items():
        assert control['enabled'].isChecked() == (name in sources)
        if name in sources:
            assert session.slots[name]['capture'] is owners[name]
            assert session.sources[name].latest.sequence == 2
            assert reopened.selection(name) == owners[name].kwargs['selection']
            assert not reopened.previews[name].pixmap().isNull()

    for index, name in enumerate(sources):
        reopened.controls[name]['enabled'].click()
        assert owners[name].cancelled and not session.source_is_live(name)
        for other in sources[index + 1:]:
            assert not owners[other].cancelled and session.source_is_live(other)
        owners[name].stop()
        session.tick()
        assert session.slots[name]['capture'] is None
    assert not registries


@pytest.mark.parametrize('saved,cameras,autostart', [
    (b'camera-b', (b'camera-a', b'camera-b'), True),
    (b'missing-camera', (b'camera-a',), False),
    (None, (b'camera-a', b'camera-b'), False),
], ids=['preferred', 'preferred-missing', 'ambiguous'])
def test_camera_switch_resolves_or_requests_a_choice(chats, app, saved, cameras, autostart):
    make, captures, _, registries, _ = chats
    chat = make()
    if saved:
        settings = empty_settings()
        settings['preferences'] = {'visionEnabled': True, 'cameraCaptureAllowed': True}
        settings['vision'] = {'cameraFingerprint': camera_fingerprint(saved)}
        assert chat.apply_settings(settings)
    monitor = chat.vision.open()
    monitor.camera_inventory = lambda: tuple(('Camera', device) for device in cameras)
    monitor.controls['webcam']['enabled'].click()
    until(app, monitor.session, lambda: monitor.cameras.count() == len(cameras))
    if not autostart:
        assert monitor.selection('webcam') is None and not captures
        index = len(cameras) - 1
        monitor.cameras.setCurrentIndex(index)
        monitor.cameras.activated.emit(index)
    until(app, monitor.session, lambda: len(captures) == 1)
    assert captures[0].kwargs['selection'] == cameras[-1]
    assert monitor.controls['webcam']['enabled'].isChecked()
    assert not registries


@pytest.mark.parametrize('cancel', ['switch', 'close', 'permission'])
def test_cancel_pending_camera_start_discards_discovery(chats, app, cancel):
    make, captures, _, registries, _ = chats
    chat = make()
    monitor = chat.vision.open()
    entered, release = Event(), Event()

    def held_inventory():
        entered.set()
        assert release.wait(4)
        return (('Fixture camera', b'fixture-camera'),)

    monitor.camera_inventory = held_inventory
    try:
        monitor.controls['webcam']['enabled'].click()
        assert entered.wait(1)
        assert not captures and not monitor.session.source_is_live('webcam')
        if cancel == 'switch':
            monitor.controls['webcam']['enabled'].click()
        elif cancel == 'close':
            monitor.close_button.click()
        else:
            chat.vision.set_permissions(True, True, False)
    finally:
        release.set()
    until(app, monitor.session, lambda: monitor.inventory is None)
    monitor.session.tick()
    assert monitor.session.slots['webcam']['selection'] is None and not captures and not registries
    if not monitor.closed:
        assert not monitor.controls['webcam']['enabled'].isChecked()


def test_camera_can_restart_while_cancelled_discovery_is_still_running(chats, app):
    make, captures, _, registries, _ = chats
    monitor = make().vision.open()
    entered, release = Event(), Event()
    discovered = []

    def changing_inventory():
        if not discovered:
            discovered.append(b'first-camera')
            entered.set()
            assert release.wait(4)
        else:
            discovered.append(b'second-camera')
        return (('Camera', discovered[-1]),)

    monitor.camera_inventory = changing_inventory
    switch = monitor.controls['webcam']['enabled']
    try:
        switch.click()
        assert entered.wait(1)
        switch.click()
        switch.click()
        assert not captures
    finally:
        release.set()
    until(app, monitor.session, lambda: len(captures) == 1)
    assert discovered == [b'first-camera', b'second-camera']
    assert captures[0].kwargs['selection'] == b'second-camera'
    assert switch.isChecked() and not registries


def test_two_chat_monitors_share_selection_and_one_capture_owner(chats):
    make, captures, _, _, _ = chats
    first, second = make(), make()
    monitor_a, monitor_b = first.vision.open(), second.vision.open()
    assert monitor_a.session is monitor_b.session
    monitor_a.region[2].setValue(64)
    monitor_a.region[3].setValue(48)
    monitor_a.controls['screen']['enabled'].setChecked(True)
    monitor_a.session.tick()
    monitor_b.refresh()
    assert len(captures) == 1 and monitor_b.controls['screen']['enabled'].isChecked()
    assert monitor_b.selection('screen') == (0, 0, 64, 48)
    first.close()
    assert not captures[0].cancelled and second.vision.session.presence.active
    second.close()
    assert captures[0].cancelled and not second.vision.session.presence.active
    assert not second.vision.settled


def test_peer_without_a_monitor_keeps_both_sources_until_last_chat_closes(chats, app):
    make, captures, _, registries, _ = chats
    first, peer = make(), make()
    monitor = first.vision.open()
    session = monitor.session
    for controls in monitor.controls.values():
        controls['enabled'].click()
    until(app, session, lambda: len(captures) == 2)
    monitor.close_button.click()
    first.close()
    assert peer.vision.session is session and not session.presence.active
    for owner in captures:
        assert not owner.cancelled
        owner.emit()
    session.tick()
    assert all(session.source_is_live(owner.source) for owner in captures)
    peer.close()
    assert all(owner.cancelled for owner in captures)
    for owner in captures:
        owner.stop()
    assert peer.shutdown() and session.settled and not registries


def test_preview_and_description_clear_when_source_disabled(chats, app):
    make, captures, _, _, _ = chats
    monitor = make().vision.open()
    monitor.controls['screen']['enabled'].setChecked(True)
    monitor.session.tick()
    captures[0].emit()
    monitor.session.tick()
    monitor.continuous_vision.click()
    captures[0].emit(level=32)
    until(app, monitor.session, lambda: monitor.session.sources['screen'].accepted is not None)
    monitor.refresh()
    assert not monitor.previews['screen'].pixmap().isNull()
    assert 'visible editor' in monitor.descriptions['screen'].text()
    monitor.controls['screen']['enabled'].setChecked(False)
    monitor.refresh()
    assert monitor.descriptions['screen'].text() == ''
    assert monitor.previews['screen'].pixmap().isNull()


def test_global_switch_clears_passive_context_and_preserves_live_previews(chats, app):
    make, captures, _, registries, clocks = chats
    chat = make()
    monitor = chat.vision.open()
    session = monitor.session
    for controls in monitor.controls.values():
        controls['enabled'].click()
    until(app, session, lambda: len(captures) == 2)
    monitor.continuous_vision.click()
    for owner in captures:
        owner.emit()
    until(app, session, lambda: all(state.accepted for state in session.sources.values()))
    assert len(registries) == 2 and session.visual_snapshot()
    monitor.close()
    reopened = chat.vision.open()
    assert reopened.continuous_vision.isChecked()
    reopened.continuous_vision.click()
    assert not session.visual_snapshot() and not session.context()
    clocks[0].now += 30_000
    for owner in captures:
        owner.emit(level=220)
    session.tick()
    reopened.refresh()
    for name in reopened.controls:
        assert session.source_is_live(name)
        assert reopened.descriptions[name].text() == ''
        assert not reopened.previews[name].pixmap().isNull()
        assert session.slots[name]['job'] is None
    assert len(registries) == 2 and all(not owner.cancelled for owner in captures)


def test_camera_analysis_failure_keeps_preview_and_disconnect_has_separate_feedback(chats, app):
    make, captures, _, registries, _ = chats
    chat = make(lambda: Registry(available=False, unavailable_code='UNCONFIGURED'))
    monitor = chat.vision.open()
    session = monitor.session
    camera_switch = monitor.controls['webcam']['enabled']
    camera_switch.click()
    until(app, session, lambda: len(captures) == 1)
    owner = captures[0]
    owner.emit()
    session.tick()
    monitor.refresh()
    assert 'Camera active' in monitor.statuses['webcam'].text() and not registries
    monitor.continuous_vision.click()
    owner.emit(level=51)
    until(app, session, lambda: bool(session.slots['webcam']['analysis_error']))
    monitor.refresh()
    assert monitor.descriptions['webcam'].text().startswith('Analysis')
    assert 'Camera active' in monitor.statuses['webcam'].text() and camera_switch.isChecked()
    assert not monitor.previews['webcam'].pixmap().isNull() and not owner.cancelled

    owner.stop((False, 'capture_failed'))
    session.tick()
    monitor.refresh()
    assert session.slots['webcam']['error'] and not session.source_is_live('webcam')
    assert 'Camera active' not in monitor.statuses['webcam'].text()
    assert 'provider' not in monitor.statuses['webcam'].text().lower()
    assert monitor.previews['webcam'].pixmap().isNull() and not camera_switch.isChecked()
    camera_switch.click()
    until(app, session, lambda: len(captures) == 2)
    assert captures[-1].kwargs['selection'] == owner.kwargs['selection']


def test_closing_monitor_cancels_its_inspection_but_keeps_selected_camera(chats, app):
    make, captures, _, registries, _ = chats
    chat = make()
    monitor = chat.vision.open()
    session = monitor.session
    monitor.controls['webcam']['enabled'].click()
    until(app, session, lambda: len(captures) == 1)
    camera = captures[0]
    camera.emit()
    session.tick()
    identity = monitor.inspect('webcam')
    assert identity is not None
    monitor.close()
    camera.emit(level=50)
    session.tick()
    assert not camera.cancelled and session.source_is_live('webcam')
    assert session.slots['webcam']['capture'] is camera and not registries
    assert session.inspection_result('webcam', identity).state == 'cancelled'


def test_fresh_inspection_control_waits_native_cleanup(chats, app):
    make, captures, _, registries, _ = chats
    monitor = make().vision.open()
    identity = monitor.inspect('screen')
    monitor.session.tick()
    captures[0].emit()
    monitor.session.tick()
    assert captures[0].cancelled and not registries
    captures[0].stop()
    monitor.session.tick()
    until(app, monitor.session, lambda: monitor.session.slots['screen']['result'] is not None)
    monitor.refresh()
    assert monitor.session.slots['screen']['result'].request_id == identity
    assert 'Fresh inspection:' in monitor.descriptions['screen'].text()
    monitor.controls['screen']['enabled'].setChecked(True)
    monitor.session.tick()
    monitor.refresh()
    assert monitor.session.slots['screen']['result'] is None
    assert monitor.descriptions['screen'].text() == ''


def test_settled_closed_session_can_be_replaced_without_reusing_sources(chats, app):
    make, captures, _, _, _ = chats
    first = make()
    monitor = first.vision.open()
    previous = monitor.session
    for controls in monitor.controls.values():
        controls['enabled'].click()
    until(app, previous, lambda: len(captures) == 2)
    monitor.continuous_vision.click()
    first.close()
    for owner in captures:
        assert owner.cancelled
        owner.stop()
    assert first.shutdown()
    second = make()
    monitor = second.vision.open()
    assert monitor is not None and monitor.session is not previous
    assert all(slot['selection'] is None for slot in monitor.session.slots.values())
    assert not monitor.continuous_vision.isChecked()
    assert not any(control['enabled'].isChecked() for control in monitor.controls.values())


def test_closing_chat_retains_blocked_camera_discovery_without_gui_wait(chats):
    import time
    make, _, _, _, _ = chats
    window = make()
    monitor = window.vision.open()
    entered, release = Event(), Event()
    def held():
        entered.set()
        release.wait(2)
        return (('Fixture camera', b'fixture-camera'),)
    monitor.camera_inventory = held
    try:
        monitor._cameras()
        assert entered.wait(1)
        started = time.monotonic()
        window.close()
        assert time.monotonic() - started < .2
        assert not window.vision.settled and monitor.inventory is not None
        window._poll()
        assert monitor.inventory is not None
        release.set()
        until(QApplication.instance(), monitor.session,
              lambda: monitor.inventory is None or monitor.inventory.stopped)
        window._poll()
        assert window.vision.settled and monitor.cameras.count() == 0
    finally:
        release.set()


@pytest.mark.parametrize('source', ['screen', 'webcam'])
def test_selection_changes_cancel_temporary_inspection_while_continuous_is_off(chats, source):
    make, captures, _, registries, _ = chats
    monitor = make().vision.open()
    if source == 'webcam':
        monitor.camera_inventory = lambda: (('Camera A', b'camera-a'), ('Camera B', b'camera-b'))
        monitor._cameras()
        until(QApplication.instance(), monitor.session, lambda: monitor.inventory is None)
        monitor.cameras.setCurrentIndex(0)
    identity = monitor.inspect(source)
    monitor.session.tick()
    owner = captures[-1]
    owner.emit()
    assert not monitor.controls[source]['enabled'].isChecked()
    if source == 'screen':
        monitor.region[0].setValue(1)
    else:
        monitor.cameras.setCurrentIndex(1)
    owner.stop()
    monitor.session.tick()
    result = monitor.session.slots[source]['result']
    assert owner.cancelled and not registries and result.request_id == identity and result.state == 'cancelled'


@pytest.mark.parametrize('value', [b'', b'not-jpeg', b'\xff\xd8\xff\xd9'])
def test_malformed_preview_is_rejected_before_gui_allocation(value):
    assert _preview(value) is None


def test_bounded_fixture_preview_is_readable(app):
    assert not _preview(jpeg()).isNull()
