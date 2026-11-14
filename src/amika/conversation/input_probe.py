"""Explicit PTT-to-chat integration with synthetic capture and provider fixtures."""

import asyncio
from array import array
from io import BytesIO
import json
import math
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


def _speech_pcm():
    samples = array('h', (round(6000 * math.sin(2 * math.pi * 220 * index / 16000))
        for index in range(9600)))
    return samples.tobytes()


def run_input_probe(data, report):
    """No microphone, playback device, normal user state or network is opened."""
    data, report = _selection(data, report)
    app = QApplication.instance() or QApplication(['amika-input-probe'])
    gui_thread = get_ident()
    now = [0.0]
    captures, clients, streams, requests, stt_requests, provider_threads = [], [], [], [], [], []
    gates = [Event() for _ in range(6)]
    checks = {}
    pcm = _speech_pcm()
    document = empty_settings()
    document['profiles']['fixture'] = {'adapter': 'openaiCompatible',
        'baseUrl': 'https://provider.test/v1', 'flags': {'supportsJsonMode': True,
            'supportsStt': True, 'supportsVerboseStt': True}}
    document['slots']['llm'] = {'profile': 'fixture', 'model': 'fixture-chat'}
    document['slots']['stt'] = {'profile': 'fixture', 'model': 'fixture-stt',
        'params': {'language': 'en'}}

    class Bytes(httpx.AsyncByteStream):
        def __init__(self, raw, *, phase=None, sse=False):
            self.raw, self.phase, self.sse, self.closed = raw, phase, sse, False
            streams.append(self)

        async def __aiter__(self):
            if self.phase is not None and self.phase > 0:
                while not gates[self.phase].is_set():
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
                    phase = len(stt_requests)
                    payload = request.content
                    start = payload.find(b'RIFF')
                    size = int.from_bytes(payload[start + 4:start + 8], 'little') + 8 if start >= 0 else 0
                    selected = payload[start:start + size] if start >= 0 else b''
                    try:
                        with wave.open(BytesIO(selected), 'rb') as source:
                            wav_valid = (source.getnchannels() == 1 and source.getsampwidth() == 2
                                and source.getframerate() == 16000 and source.readframes(source.getnframes()) == pcm)
                    except (ValueError, EOFError, wave.Error):
                        wav_valid = False
                    stt_requests.append({'wav_valid': wav_valid,
                        'selected_slot': b'fixture-stt' in payload,
                        'verbose_json': b'verbose_json' in payload,
                        'language': b'name="language"' in payload and b'\r\n\r\nen\r\n' in payload})
                    raw = json.dumps({'text': 'Synthetic input message.' if phase == 0 else 'Obsolete input message.',
                        'duration': .6, 'segments': [{'text': 'Synthetic input message.',
                            'no_speech_prob': .01, 'avg_logprob': -.1, 'compression_ratio': 1.1}]})
                    return httpx.Response(200, headers={'content-type': 'application/json'},
                        stream=Bytes(raw, phase=phase))
                body = json.loads(request.content)
                stage = 'surface' if body.get('max_tokens') == 256 else 'deep'
                requests.append({'stage': stage, 'body': body})
                raw = json.dumps({'status': 'ok', 'mode': 'say+think', 'segments': [
                    {'emotion': 'netral', 'register': 'casual', 'text': 'Input received.'}]}) if stage == 'surface' else json.dumps(
                    {'segments': [{'emotion': 'netral', 'register': 'serious',
                        'text': 'Input received. The fixture reply is complete.'}]})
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

    class Capture:
        def __init__(self, seconds, *, push_to_talk=False):
            self.seconds, self.push_to_talk = seconds, push_to_talk
            self.thread = get_ident()
            self.result = None
            self.cancelled = self.released = self.stopped = False
            self.pcm = pcm
            captures.append(self)

        def finish(self):
            self.released = True
            self.result = True, self.pcm

        def cancel(self):
            self.cancelled = True

        def poll(self):
            return self.result

        def wait(self, timeout=None):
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
                raise RuntimeError('The bounded native input fixture did not settle.')
            app.processEvents()
            time.sleep(.002)
        app.processEvents()

    def release_capture(*, silence=False):
        assert window.voice_input.start()
        capture = captures[-1]
        if silence:
            capture.pcm = bytes(6400)
        assert window.voice_input.finish()
        return capture

    window = None
    result = {'valid': False, 'checks': checks, 'provider_fixture': True, 'device_fixture': True,
        'real_provider_contacted': False, 'physical_microphone_verified': False,
        'physical_audio_verified': False, 'release_accepted': False}
    try:
        window = ChatWindow(AppPaths(data), registry_factory=OwnedRegistry, capture_factory=Capture,
            automation_clock=lambda: now[0])
        window.show()
        app.processEvents()
        checks['opening_is_lazy_and_microphone_defaults_off'] = (not window.voice_input.checkbox.isChecked()
            and not captures and not requests and not stt_requests and not clients
            and not data.joinpath('settings.json').exists())
        checks['capture_requires_explicit_opt_in'] = not window.voice_input.start() and not captures
        window.voice_input.checkbox.setChecked(True)
        checks['microphone_toggle_does_not_capture'] = not captures and not stt_requests
        assert window.voice_input.start()
        first = captures[-1]
        checks['press_starts_only_owned_push_to_talk'] = (first.seconds == 30 and first.push_to_talk
            and window.voice_input.busy and not stt_requests)
        assert window.voice_input.finish()
        window.voice_input.tick()
        app.processEvents()
        checks['release_waits_for_native_capture_cleanup'] = (first.released and not first.stopped
            and window.voice_input.busy and not stt_requests)
        first.settle()
        wait(lambda: len(stt_requests) == 1 and window.active_turn is None and len(window._history) == 2)
        checks['actual_wav_and_saved_stt_slot_admitted'] = all(stt_requests[0].values())
        checks['transcript_uses_ordinary_staged_chat_history'] = (window._history == [
            {'role': 'user', 'content': 'Synthetic input message.'},
            {'role': 'assistant', 'content': 'Input received. The fixture reply is complete.'}]
            and [request['stage'] for request in requests] == ['surface', 'deep']
            and all(request['body']['messages'][-1]['content'] == 'Synthetic input message.' for request in requests))
        silence = release_capture(silence=True)
        silence.settle()
        wait(lambda: window.voice_input.settled)
        checks['short_capture_creates_no_provider_request'] = len(stt_requests) == 1 and len(window._history) == 2
        typed = release_capture()
        typed.settle()
        wait(lambda: len(stt_requests) == 2)
        window.input.setPlainText('A newer typed message.')
        gates[1].set()
        wait(lambda: window.voice_input.settled)
        checks['typing_fences_stale_stt_delivery'] = (window.input.toPlainText() == 'A newer typed message.'
            and len(window._history) == 2 and len(requests) == 2 and window.active_turn is None)
        window.input.clear()
        cancelled = release_capture()
        cancelled.settle()
        wait(lambda: len(stt_requests) == 3)
        window.voice_input.cancel()
        gates[2].set()
        wait(lambda: window.voice_input.settled)
        checks['cancel_fences_stale_stt_delivery'] = (len(requests) == 2 and len(window._history) == 2
            and window.active_turn is None and not window.input.toPlainText())
        muted = release_capture()
        muted.settle()
        wait(lambda: len(stt_requests) == 4)
        window.voice_input.checkbox.setChecked(False)
        gates[3].set()
        wait(lambda: window.voice_input.settled)
        checks['microphone_disable_fences_stale_stt_delivery'] = (len(requests) == 2
            and len(window._history) == 2 and window.active_turn is None)
        window.voice_input.checkbox.setChecked(True)
        closing = release_capture()
        closing.settle()
        wait(lambda: len(stt_requests) == 5)
        window.close()
        gates[4].set()
        wait(lambda: window.voice_input.worker_closed and window._worker_closed)
        checks['close_cancels_stt_without_inventing_chat'] = (len(requests) == 2 and len(window._history) == 2
            and not window.isVisible())
        checks['provider_io_and_capture_control_keep_thread_ownership'] = (bool(provider_threads)
            and all(thread != gui_thread for thread in provider_threads)
            and all(capture.thread == gui_thread for capture in captures))
        checks['all_fixture_providers_and_captures_closed'] = (all(client.is_closed for client in clients)
            and all(stream.closed for stream in streams) and all(capture.stopped for capture in captures))
        result['valid'] = all(checks.values())
    except (Exception, AssertionError):
        result['code'] = 'input_fixture_failed'
    finally:
        for gate in gates:
            gate.set()
        if window is not None:
            result['owned_workers_stopped'] = window.shutdown(timeout=3)
            result['native_window_closed'] = not window.isVisible()
        result['owned_capture_workers_stopped'] = all(capture.close(timeout=3) for capture in captures)
        result['valid'] = (result['valid'] and result.get('owned_workers_stopped', False)
            and result.get('native_window_closed', False) and result['owned_capture_workers_stopped'])
        result['checks'] = {key: bool(value) for key, value in checks.items()}
        result['stt_requests'] = len(stt_requests)
        result['stage_requests'] = len(requests)
        result['capture_sessions'] = len(captures)
        with _pin_cache(report.parent, create=True):
            with report.open('x', encoding='utf-8') as output:
                json.dump(result, output, indent=2)
    return result
