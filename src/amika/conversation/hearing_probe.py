"""Hands-free VAD/STT/chat integration with synthetic capture observations."""

import asyncio
from array import array
from io import BytesIO
import json
from threading import Event, get_ident
import time
import wave

import httpx
from PySide6.QtWidgets import QApplication

from amika.avatar.physics import _pin_cache
from amika.core.paths import AppPaths
from amika.providers import ProviderRegistry
from amika.settings.schema import empty_settings
from amika.ui.chat_window import ChatWindow
from .probe import _selection


def _frame_pcm(level):
    return array('h', [round(level * 32768)] * 512).tobytes()


def run_hearing_probe(data, report):
    """Use explicit fresh local storage; no native microphone is constructed."""
    from amika.audio.listening_worker import CaptureFrame

    data, report = _selection(data, report)
    app = QApplication.instance() or QApplication(['amika-hearing-probe'])
    gui_thread = get_ident()
    now = [0.0]
    captures, clients, streams, requests, stt_requests, provider_threads = [], [], [], [], [], []
    expected_pcm = []
    stt_gate = Event()
    checks = {}
    document = empty_settings()
    document['profiles']['fixture'] = {'adapter': 'openaiCompatible',
        'baseUrl': 'https://provider.test/v1', 'flags': {'supportsJsonMode': True,
            'supportsStt': True, 'supportsVerboseStt': True}}
    document['slots']['llm'] = {'profile': 'fixture', 'model': 'fixture-chat'}
    document['slots']['stt'] = {'profile': 'fixture', 'model': 'fixture-stt'}

    class Bytes(httpx.AsyncByteStream):
        def __init__(self, raw, *, stt=False, sse=False):
            self.raw, self.stt, self.sse, self.closed = raw, stt, sse, False
            streams.append(self)

        async def __aiter__(self):
            if self.stt:
                while not stt_gate.is_set():
                    await asyncio.sleep(.005)
            if self.sse:
                for index in range(0, len(self.raw), 11):
                    value = {'choices': [{'delta': {'content': self.raw[index:index + 11]}}]}
                    yield ('data: ' + json.dumps(value) + '\n\n').encode('utf-8')
                yield b'data: [DONE]\n\n'
            else:
                yield self.raw.encode('utf-8')

        async def aclose(self):
            self.closed = True

    class OwnedRegistry:
        def __init__(self):
            async def handle(request):
                provider_threads.append(get_ident())
                if request.url.path.endswith('/audio/transcriptions'):
                    payload = request.content
                    start = payload.find(b'RIFF')
                    size = int.from_bytes(payload[start + 4:start + 8], 'little') + 8 if start >= 0 else 0
                    selected = payload[start:start + size] if start >= 0 else b''
                    number = len(stt_requests)
                    try:
                        with wave.open(BytesIO(selected), 'rb') as source:
                            recorded = source.readframes(source.getnframes())
                            wav_valid = (source.getnchannels() == 1 and source.getsampwidth() == 2
                                and source.getframerate() == 16000 and recorded == expected_pcm[number])
                    except (ValueError, EOFError, IndexError, wave.Error):
                        wav_valid = False
                    stt_requests.append({'wav_valid': wav_valid, 'selected_slot': b'fixture-stt' in payload,
                        'verbose_json': b'verbose_json' in payload})
                    raw = json.dumps({'text': 'Synthetic hands-free message.', 'segments': [
                        {'text': 'Synthetic hands-free message.', 'no_speech_prob': .01}]})
                    return httpx.Response(200, headers={'content-type': 'application/json'},
                        stream=Bytes(raw, stt=True))
                body = json.loads(request.content)
                stage = 'surface' if body.get('max_tokens') == 256 else 'deep'
                requests.append({'stage': stage, 'body': body})
                raw = json.dumps({'status': 'ok', 'mode': 'say+think', 'segments': [
                    {'emotion': 'netral', 'register': 'casual', 'text': 'Voice received.'}]}) if stage == 'surface' else json.dumps(
                    {'segments': [{'emotion': 'netral', 'register': 'serious',
                        'text': 'Voice received. The native fixture reply is complete.'}]})
                return httpx.Response(200, headers={'content-type': 'text/event-stream'}, stream=Bytes(raw, sse=True))
            self.client = httpx.AsyncClient(transport=httpx.MockTransport(handle))
            clients.append(self.client)
            self.registry = ProviderRegistry(document, None, client=self.client)

        def get(self, slot):
            return self.registry.get(slot)

        def status(self, slot):
            return self.registry.status(slot)

        def reply_options(self):
            return self.registry.reply_options()

        async def aclose(self):
            try:
                await self.registry.aclose()
            finally:
                await self.client.aclose()

    class Listener:
        def __init__(self, *, session_id, generation, seconds=30):
            self.session_id, self.generation, self.seconds = session_id, generation, seconds
            self.sequence, self.offset = 0, 0
            self.thread = get_ident()
            self.frames = []
            self.result = None
            self.cancelled = self.released = self.stopped = False
            captures.append(self)

        def frame(self, level):
            self.sequence += 1
            pcm = _frame_pcm(level)
            self.frames.append(CaptureFrame(self.session_id, self.generation, self.sequence,
                self.offset, pcm, now[0] * 1000, echo_cancelled=True))
            self.offset += 512
            return pcm

        def drain(self):
            frames, self.frames = tuple(self.frames), []
            return frames

        def finish(self):
            self.released = True
            self.result = True, 'capture_complete'

        def cancel(self):
            self.cancelled = True
            self.result = False, 'capture_cancelled'

        def poll(self):
            return self.result

        def settle(self):
            self.stopped = True

        def close(self, timeout=0):
            self.cancelled = True
            if timeout > 0:
                self.stopped = True
            return self.stopped

    deadline = time.monotonic() + 20
    def wait(predicate):
        while not predicate():
            if time.monotonic() >= deadline:
                raise RuntimeError('The bounded native hearing fixture did not settle.')
            app.processEvents()
            time.sleep(.002)
        app.processEvents()

    def feed(listener, level, count):
        data = bytearray()
        for _ in range(count):
            now[0] += .032
            data.extend(listener.frame(level))
            window.hearing.tick()
            app.processEvents()
        return bytes(data)

    window = None
    result = {'valid': False, 'checks': checks, 'provider_fixture': True, 'device_fixture': True,
        'real_provider_contacted': False, 'physical_microphone_verified': False,
        'physical_audio_verified': False, 'release_accepted': False}
    try:
        window = ChatWindow(AppPaths(data), registry_factory=OwnedRegistry, listening_factory=Listener,
            automation_clock=lambda: now[0])
        window.show()
        app.processEvents()
        checks['opening_is_lazy_and_hands_free_defaults_off'] = (not window.hearing.checkbox.isChecked()
            and not window.voice_input.checkbox.isChecked() and not captures and not clients
            and not requests and not stt_requests and not data.joinpath('settings.json').exists())
        window.hearing.checkbox.setChecked(True)
        window.hearing.tick()
        checks['hands_free_requires_microphone_opt_in'] = not captures and not stt_requests
        window.voice_input.checkbox.setChecked(True)
        wait(lambda: window.hearing.worker is not None)
        first = window.hearing.worker
        checks['explicit_listener_has_bounded_owned_epoch'] = (first.seconds == 30
            and first.session_id and first.generation > 0 and window.hearing.listening)
        feed(first, .05, 4)
        checks['idle_below_start_threshold_does_not_claim_input'] = not window.hearing.busy and not stt_requests
        voiced = feed(first, .08, 2)
        checks['detected_voice_claims_input'] = window.hearing.busy and not stt_requests
        voiced += feed(first, .045, 14)
        checks['stop_threshold_hysteresis_preserves_speech'] = window.hearing.busy and not first.released
        voiced += feed(first, 0, 29)
        checks['silence_delay_never_finishes_early'] = not first.released and not stt_requests
        voiced += feed(first, 0, 1)
        expected_pcm.append(voiced)
        checks['silence_segment_waits_for_native_cleanup'] = (first.released and first.result == (True, 'capture_complete')
            and not first.stopped and not stt_requests and window.hearing.busy)
        first.settle()
        wait(lambda: len(stt_requests) == 1)
        checks['actual_captured_pcm_becomes_saved_slot_wav'] = all(stt_requests[0].values())
        stt_gate.set()
        wait(lambda: window.active_turn is None and len(window._history) == 2)
        checks['hands_free_transcript_uses_native_staged_chat'] = (window._history == [
            {'role': 'user', 'content': 'Synthetic hands-free message.'},
            {'role': 'assistant', 'content': 'Voice received. The native fixture reply is complete.'}]
            and [request['stage'] for request in requests] == ['surface', 'deep'])
        wait(lambda: window.hearing.worker is not None and window.hearing.worker is not first)
        second = window.hearing.worker
        checks['clean_epoch_restarts_without_parallel_capture'] = (first.stopped and first.cancelled
            and second.generation > first.generation and not window.hearing.busy)
        second.frames.append(CaptureFrame(first.session_id, first.generation, 1, 0,
            _frame_pcm(.2), now[0] * 1000, echo_cancelled=True))
        window.hearing.tick()
        app.processEvents()
        checks['stale_epoch_frame_cannot_become_speech'] = (len(stt_requests) == 1
            and len(window._history) == 2 and not window.hearing.halted)
        second.settle()
        wait(lambda: window.hearing.worker is not None and window.hearing.worker is not second)
        second = window.hearing.worker
        feed(second, .08, 2)
        window.input.setPlainText('A newer typed message.')
        window.hearing.tick()
        second.settle()
        wait(lambda: not window.hearing.busy)
        checks['typing_cancels_captured_voice_and_preserves_draft'] = (second.cancelled
            and window.input.toPlainText() == 'A newer typed message.' and len(stt_requests) == 1)
        window.input.clear()
        wait(lambda: window.hearing.worker is not None and window.hearing.worker is not second)
        third = window.hearing.worker
        feed(third, .08, 2)
        window.voice_input.checkbox.setChecked(False)
        window.hearing.tick()
        third.settle()
        wait(lambda: not window.hearing.busy)
        checks['microphone_disable_cancels_unfinished_segment'] = (third.cancelled
            and len(stt_requests) == 1 and len(window._history) == 2)
        window.voice_input.checkbox.setChecked(True)
        wait(lambda: window.hearing.worker is not None and window.hearing.worker is not third)
        fourth = window.hearing.worker
        feed(fourth, .08, 2)
        window.close()
        fourth.settle()
        wait(lambda: window._worker_closed and window.voice_input.worker_closed and window.hearing.settled)
        checks['close_fences_voice_and_stops_capture'] = fourth.cancelled and not window.isVisible() and len(stt_requests) == 1
        checks['capture_control_and_provider_io_keep_thread_ownership'] = (bool(provider_threads)
            and all(thread != gui_thread for thread in provider_threads)
            and all(capture.thread == gui_thread for capture in captures))
        checks['all_fixture_provider_and_capture_owners_closed'] = (all(client.is_closed for client in clients)
            and all(stream.closed for stream in streams) and all(capture.stopped for capture in captures))
        result['valid'] = all(bool(value) for value in checks.values())
    except (Exception, AssertionError):
        result['code'] = 'hearing_fixture_failed'
    finally:
        stt_gate.set()
        if window is not None:
            result['owned_workers_stopped'] = window.shutdown(timeout=3)
            result['native_window_closed'] = not window.isVisible()
        result['owned_capture_workers_stopped'] = all(capture.close(timeout=3) for capture in captures)
        result['valid'] = (result['valid'] and result.get('owned_workers_stopped', False)
            and result.get('native_window_closed', False) and result['owned_capture_workers_stopped'])
        result['checks'] = {key: bool(value) for key, value in checks.items()}
        result['stt_requests'] = len(stt_requests)
        result['stage_requests'] = len(requests)
        result['capture_epochs'] = len(captures)
        with _pin_cache(report.parent, create=True):
            with report.open('x', encoding='utf-8') as output:
                json.dump(result, output, indent=2)
    return result
