"""Native vision monitor and saved-slot transport with deterministic fixtures."""

import base64
from collections import Counter, deque
import json
from threading import get_ident
import time
from types import SimpleNamespace

import httpx
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QApplication

from amika.conversation.probe import _selection
from amika.providers import ProviderRegistry
from amika.settings.schema import empty_settings
from amika.ui.vision_monitor import VisionMonitor
from .contracts import CaptureFrame
from .image import encode_image
from .session import VisionSession


def run_vision_probe(data, report):
    """Explicit fresh .local paths; no physical capture or configured provider."""
    data, report = _selection(data, report)
    app = QApplication.instance() or QApplication(['amika-vision-probe'])
    gui_thread = get_ident()
    now = [1000.]
    captures, requests, clients, streams, provider_threads = [], [], [], [], []
    expected_images, checks = [], {}
    document = empty_settings()
    document['profiles']['fixture'] = {'adapter': 'openaiCompatible',
        'baseUrl': 'https://provider.test/v1', 'flags': {'supportsImages': True}}
    document['slots']['vision'] = {'profile': 'fixture', 'model': 'fixture-vision'}

    class Bytes(httpx.AsyncByteStream):
        def __init__(self):
            self.closed = False
            streams.append(self)

        async def __aiter__(self):
            value = {'choices': [{'delta': {'content': 'A visible fixture window.'}}]}
            yield ('data: ' + json.dumps(value) + '\n\n').encode('utf-8')
            yield b'data: [DONE]\n\n'

        async def aclose(self):
            self.closed = True

    def registry_factory():
        async def handle(request):
            provider_threads.append(get_ident())
            payload = json.loads(request.content)
            requests.append(payload)
            return httpx.Response(200, headers={'content-type': 'text/event-stream'}, stream=Bytes())
        client = httpx.AsyncClient(transport=httpx.MockTransport(handle))
        clients.append(client)
        registry = ProviderRegistry(document, None, client=client)
        class OwnedRegistry:
            def get(self, slot):
                return registry.get(slot)

            def status(self, slot):
                return registry.status(slot)

            async def aclose(self):
                await registry.aclose()
                await client.aclose()
        return OwnedRegistry()

    class Capture:
        def __init__(self, **kwargs):
            self.values = kwargs
            self.frames = deque()
            self.sequence = 0
            self.result, self.stopped = None, False
            self.cancelled = False
            captures.append(self)

        def emit(self, color=0xff335577, *, session_id=None):
            self.sequence += 1
            raw = QImage(32, 24, QImage.Format.Format_RGB888)
            raw.fill(color)
            image, signature = encode_image(raw, self.values['source'])
            frame = CaptureFrame(self.values['source'], session_id or self.values['session_id'],
                self.values['generation'], self.sequence, now[0], image, signature)
            self.frames.clear()
            self.frames.append(frame)
            return frame

        def drain(self):
            values = tuple(self.frames)
            self.frames.clear()
            return values

        def cancel(self):
            self.cancelled = True

        def stop(self):
            self.stopped, self.result = True, (False, 'capture_cancelled')

        def close(self, timeout=0):
            if timeout > 0 and self.cancelled:
                self.stop()
            return self.stopped

    session = VisionSession(registry_factory, capture_factory=Capture, clock=lambda: now[0])
    monitors = []
    clean = False

    def monitor():
        value = VisionMonitor(session, affinity_factory=lambda *args: SimpleNamespace(applied=True),
            camera_inventory=lambda: (('Fixture camera', b'fixture-camera'),))
        monitors.append(value)
        value.show()
        app.processEvents()
        return value

    def until(predicate):
        deadline = time.monotonic() + 3
        while not predicate():
            session.tick()
            app.processEvents()
            time.sleep(.002)
            if time.monotonic() >= deadline:
                raise RuntimeError('Vision fixture did not settle.')

    try:
        checks['session_is_lazy_without_sources_or_monitors'] = (
            session.settled and not session.continuous_vision and not captures and not clients)
        first = monitor()
        checks['opening_monitor_does_not_opt_in_or_discover_camera'] = (
            not captures and not clients and first.cameras.count() == 0
            and not first.continuous_vision.isChecked()
            and not any(control['enabled'].isChecked() for control in first.controls.values()))
        first.region[2].setValue(64)
        first.region[3].setValue(48)
        first.controls['screen']['enabled'].setChecked(True)
        session.tick()
        screen = captures[-1]
        checks['screen_uses_explicit_region_and_owned_session'] = screen.values['selection'] == (0, 0, 64, 48)
        first._cameras()
        until(lambda: first.cameras.count() == 1)
        first.cameras.setCurrentIndex(0)
        first.controls['webcam']['enabled'].setChecked(True)
        session.tick()
        camera = captures[-1]
        checks['camera_has_independent_selected_device_and_session'] = (camera.values['selection'] == b'fixture-camera'
            and camera.values['session_id'] != screen.values['session_id'])
        checks['source_switches_wait_for_first_frames'] = not any(session.source_is_live(name) for name in session.sources)
        screen.emit()
        camera_color = 0xffb23b26
        camera.emit(camera_color)
        session.tick()
        first.refresh()
        checks['local_previews_work_without_automatic_analysis'] = (
            all(session.source_is_live(name) and not first.previews[name].pixmap().isNull() for name in session.sources)
            and not clients and not requests and not session.context())

        second = monitor()
        first.close_button.click()
        checks['one_surviving_monitor_keeps_continuous_owners'] = session.presence.active and not screen.cancelled and not camera.cancelled
        second.close()
        now[0] += 1000
        screen_frame = screen.emit()
        camera_frame = camera.emit(camera_color)
        session.tick()
        checks['capture_continues_without_a_monitor_or_provider'] = (
            not session.presence.active and not screen.cancelled and not camera.cancelled
            and session.sources['screen'].latest is screen_frame and session.sources['webcam'].latest is camera_frame
            and not clients and not requests)
        third = monitor()
        third.refresh()
        checks['reopened_monitor_reuses_live_capture_and_previews'] = (
            len(captures) == 2 and session.slots['screen']['capture'] is screen and session.slots['webcam']['capture'] is camera
            and all(third.controls[name]['enabled'].isChecked() and not third.previews[name].pixmap().isNull()
                    for name in session.sources))
        third.continuous_vision.setChecked(True)
        expected_images.extend((screen_frame.image, camera_frame.image))
        until(lambda: all(source.accepted is not None for source in session.sources.values()))
        third.refresh()
        checks['automatic_analysis_describes_both_live_sources'] = (
            session.continuous_vision and len(requests) == 2
            and all('fixture window' in third.descriptions[name].text() for name in session.sources))
        third.close()
        checks['vision_context_survives_last_monitor_close'] = not session.presence.active and 'saat ini' in session.context()
        now[0] += 2000
        screen.emit()
        session.tick()
        checks['unchanged_frame_reverifies_without_provider_call'] = len(requests) == 2 and session.sources['screen'].stats['unchanged'] > 0
        now[0] += 5001
        checks['expired_observation_is_not_current_context'] = session.context() == ''
        changed = screen.emit(0xffeeeeee)
        camera.emit(camera_color)
        expected_images.append(changed.image)
        until(lambda: session.sources['screen'].accepted.verified_at_ms == now[0])
        checks['changed_scene_is_analyzed_while_monitor_closed'] = len(requests) == 3 and not session.presence.active

        fourth = monitor()
        fourth.continuous_vision.setChecked(False)
        now[0] += 2000
        screen.emit(0xff121212)
        camera.emit(0xff335577)
        session.tick()
        checks['stopping_analysis_clears_context_and_keeps_local_sources_live'] = (
            not session.continuous_vision and not session.context() and len(requests) == 3
            and all(session.source_is_live(name) and session.slots[name]['job'] is None for name in session.sources))
        fourth.controls['webcam']['enabled'].setChecked(False)
        checks['switching_camera_off_keeps_screen_live'] = camera.cancelled and not screen.cancelled and session.source_is_live('screen')
        camera.stop()
        fourth.close_button.click()

        identity = session.inspect('screen', screen.values['selection'], question='What is visible now?')
        screen.stop()
        session.tick()
        explicit = session.slots['screen']['capture']
        explicit.emit(session_id=screen.values['session_id'])
        session.tick()
        checks['retired_capture_frame_cannot_reach_provider'] = len(requests) == 3 and session.sources['screen'].latest is None
        frame = explicit.emit(0xff658d22)
        expected_images.append(frame.image)
        session.tick()
        checks['temporary_fresh_inspection_waits_native_cleanup'] = explicit.cancelled and len(requests) == 3
        explicit.stop()
        session.tick()
        until(lambda: session.inspection_result('screen', identity) is not None)
        result = session.inspection_result('screen', identity)
        checks['explicit_inspection_works_with_analysis_off_and_monitor_closed'] = (
            not session.presence.active and not session.continuous_vision and result.state == 'completed'
            and result.description == 'A visible fixture window.' and not session.context())
        actual_images = [base64.b64decode(request['messages'][0]['content'][0]['image_url']['url'].split(',', 1)[1])
                         for request in requests]
        checks['saved_vision_slot_sends_exact_admitted_images'] = Counter(actual_images) == Counter(expected_images) and all(
            request['model'] == 'fixture-vision' for request in requests)
        checks['provider_io_stays_off_gui_thread'] = bool(provider_threads) and all(value != gui_thread for value in provider_threads)
    finally:
        for value in monitors:
            value.close()
        clean = session.shutdown()
        checks['all_capture_provider_and_gui_owners_closed'] = (clean and all(owner.stopped for owner in captures)
            and all(client.is_closed for client in clients) and all(stream.closed for stream in streams)
            and all(value.closed and value.settled for value in monitors))
        for value in monitors:
            value.deleteLater()
        session.deleteLater()
        app.processEvents()
    result = {'valid': bool(checks) and all(checks.values()), 'checks': checks,
        'provider_fixture': True, 'device_fixture': True, 'real_provider_contacted': False,
        'physical_audio_verified': False, 'physical_screen_verified': False,
        'physical_camera_verified': False, 'release_accepted': False,
        'owned_workers_stopped': clean, 'owned_capture_workers_stopped': clean,
        'owned_camera_inventory_workers_stopped': all(value.settled for value in monitors),
        'native_window_closed': all(value.closed for value in monitors),
        'vision_requests': len(requests), 'capture_sessions': len(captures)}
    report.write_text(json.dumps(result, indent=2, allow_nan=False) + '\n', encoding='utf-8')
    return result
