"""Native vision monitor and saved-slot transport with deterministic fixtures."""

import base64
from collections import deque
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
        checks['session_is_lazy_without_sources_or_monitors'] = session.settled and not captures and not clients
        first = monitor()
        checks['opening_monitor_does_not_opt_in_or_discover_camera'] = not captures and not clients and first.cameras.count() == 0
        first.region[2].setValue(64)
        first.region[3].setValue(48)
        first.controls['screen']['enabled'].setChecked(True)
        session.tick()
        screen = captures[-1]
        checks['screen_uses_explicit_region_and_owned_session'] = screen.values['selection'] == (0, 0, 64, 48)
        frame = screen.emit()
        expected_images.append(frame.image)
        session.tick()
        until(lambda: session.sources['screen'].accepted is not None)
        first.refresh()
        checks['native_monitor_shows_bounded_preview_and_description'] = (not first.previews['screen'].pixmap().isNull()
            and 'fixture window' in first.descriptions['screen'].text())
        checks['vision_context_is_current_for_matching_scene'] = 'saat ini' in session.context()
        before = len(requests)
        now[0] += 2000
        screen.emit()
        session.tick()
        checks['unchanged_frame_reverifies_without_provider_call'] = len(requests) == before and session.sources['screen'].stats['unchanged'] == 1
        now[0] += 5001
        checks['expired_observation_is_not_current_context'] = session.context() == ''
        first._cameras()
        until(lambda: first.cameras.count() == 1)
        first.controls['webcam']['enabled'].setChecked(True)
        session.tick()
        camera = captures[-1]
        frame = camera.emit()
        expected_images.append(frame.image)
        session.tick()
        until(lambda: session.sources['webcam'].accepted is not None)
        checks['camera_has_independent_selected_device_and_session'] = (camera.values['selection'] == b'fixture-camera'
            and camera.values['session_id'] != screen.values['session_id'])
        second = monitor()
        first.close()
        checks['one_surviving_monitor_keeps_continuous_owners'] = session.presence.active and not screen.cancelled and not camera.cancelled
        second.close()
        checks['last_monitor_cancels_capture_and_clears_context'] = not session.presence.active and screen.cancelled and camera.cancelled and session.context() == ''
        third = monitor()
        session.tick()
        checks['reopen_waits_for_prior_native_capture_cleanup'] = len(captures) == 2
        screen.stop()
        camera.stop()
        session.tick()
        until(lambda: len(captures) == 4)
        restarted_screen = next(value for value in captures[2:] if value.values['source'] == 'screen')
        restarted_screen.emit(session_id=screen.values['session_id'])
        session.tick()
        checks['retired_capture_frame_cannot_reach_provider'] = len(requests) == 2 and session.sources['screen'].latest is None
        third.close()
        for owner in captures:
            owner.stop()
        until(lambda: session.settled)
        identity = session.inspect('screen', (0, 0, 64, 48), question='What is visible now?')
        session.tick()
        explicit = captures[-1]
        frame = explicit.emit()
        expected_images.append(frame.image)
        session.tick()
        checks['temporary_fresh_inspection_waits_native_cleanup'] = explicit.cancelled and len(requests) == 2
        explicit.stop()
        session.tick()
        until(lambda: session.slots['screen']['result'] is not None)
        result = session.slots['screen']['result']
        checks['fresh_inspection_uses_new_image_without_monitor_or_cache'] = (result.request_id == identity
            and result.state == 'completed' and result.description == 'A visible fixture window.' and session.context() == '')
        actual_images = [base64.b64decode(request['messages'][0]['content'][0]['image_url']['url'].split(',', 1)[1])
                         for request in requests]
        checks['saved_vision_slot_sends_exact_admitted_images'] = actual_images == expected_images and all(
            request['model'] == 'fixture-vision' for request in requests)
        checks['provider_io_stays_off_gui_thread'] = bool(provider_threads) and all(value != gui_thread for value in provider_threads)
    finally:
        for value in monitors:
            value.close()
        for owner in captures:
            owner.stop()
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
