"""Native voice integration with synthetic provider bytes and device progress."""

import asyncio
from io import BytesIO
import json
from threading import Event, get_ident
import time
import wave

import httpx
import msgpack
from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QApplication

from amika.audio.wasapi import RenderSnapshot
from amika.audio.wasapi_player import WasapiPcmPlayer
from amika.audio.wasapi_worker import PlaybackOutcome
from amika.avatar.physics import _pin_cache
from amika.avatar.playback_events import validate_playback_event
from amika.core.paths import AppPaths
from amika.providers import ProviderRegistry
from amika.settings.schema import empty_settings
from amika.ui.avatar_playback import AvatarPlaybackRelay
from amika.ui.chat_window import ChatWindow
from .probe import _selection


def _wav():
    buffer = BytesIO()
    with wave.open(buffer, 'wb') as output:
        output.setnchannels(1)
        output.setsampwidth(2)
        output.setframerate(24000)
        output.writeframes(b'\x01\x02' * 2400)
    return buffer.getvalue()


def run_voice_probe(data, report):
    """Explicit fresh .local state; never instantiate a real audio worker."""
    data, report = _selection(data, report)
    app = QApplication.instance() or QApplication(['amika-voice-probe'])
    gui_thread = get_ident()
    requests, clients, streams, sockets, workers, speech_requests = [], [], [], [], [], []
    provider_threads = []
    gates = [Event() for _ in range(3)]
    checks = {}
    audio = _wav()
    document = empty_settings()
    document['profiles']['chatFixture'] = {'adapter': 'openaiCompatible',
        'baseUrl': 'https://provider.test/v1', 'flags': {'supportsJsonMode': True}}
    document['profiles']['voiceFixture'] = {'adapter': 'fishAudio',
        'baseUrl': 'wss://voice.test/v1/tts'}
    document['slots']['llm'] = {'profile': 'chatFixture', 'model': 'fixture-chat'}
    document['slots']['tts'] = {'profile': 'voiceFixture', 'model': 'fixture-voice',
        'params': {'format': 'wav', 'expression': {'mergeShortSentences': {'enabled': False}}}}

    class Bytes(httpx.AsyncByteStream):
        def __init__(self, phase, stage):
            self.phase, self.stage, self.closed = phase, stage, False
            streams.append(self)

        async def __aiter__(self):
            if self.stage == 'surface':
                raw = json.dumps({'status': 'ok', 'mode': 'say+think', 'segments': [
                    {'emotion': 'sayang', 'register': 'casual', 'text': 'Fixture reaction.'}]})
            else:
                raw = ('{"segments":[{"emotion":"kagum","register":"serious",'
                    '"speechEmotion":"excited","text":"Fixture reaction. Fixture continuation. ')
            for index in range(0, len(raw), 9):
                value = {'choices': [{'delta': {'content': raw[index:index + 9]}}]}
                yield ('data: ' + json.dumps(value) + '\n\n').encode('utf-8')
            if self.stage == 'deep':
                while not gates[self.phase].is_set():
                    await asyncio.sleep(.005)
                tail = '"}],"reflectionRequest":"Private fixture guidance."}'
                value = {'choices': [{'delta': {'content': tail}}]}
                yield ('data: ' + json.dumps(value) + '\n\n').encode('utf-8')
            yield b'data: [DONE]\n\n'

        async def aclose(self):
            self.closed = True

    class Socket:
        def __init__(self, phase):
            self.phase, self.closed, self.sent = phase, False, []
            sockets.append(self)

        async def __aenter__(self):
            provider_threads.append(get_ident())
            return self

        async def __aexit__(self, *args):
            self.closed = True

        async def send(self, value):
            self.sent.append(msgpack.unpackb(value, raw=False))

        async def __aiter__(self):
            for index in range(0, len(audio), 137):
                yield msgpack.packb({'event': 'audio', 'audio': audio[index:index + 137]}, use_bin_type=True)
                await asyncio.sleep(0)
            yield msgpack.packb({'event': 'finish', 'reason': 'stop'}, use_bin_type=True)

    class OwnedRegistry:
        def __init__(self):
            self.phase = len(clients)
            self.trace = None
            async def handle(request):
                provider_threads.append(get_ident())
                body = json.loads(request.content)
                stage = 'surface' if body.get('max_tokens') == 256 else 'deep'
                requests.append({'phase': self.phase, 'stage': stage, 'body': body})
                return httpx.Response(200, headers={'content-type': 'text/event-stream'},
                    stream=Bytes(self.phase, stage))
            self.client = httpx.AsyncClient(transport=httpx.MockTransport(handle))
            clients.append(self.client)
            self.registry = ProviderRegistry(document, None, client=self.client,
                ws_connect=lambda *args, **kwargs: Socket(self.phase))

        def get(self, slot):
            provider = self.registry.get(slot)
            if slot != 'tts' or provider is None:
                return provider
            if self.trace is None:
                phase = self.phase
                class Trace:
                    def stream(self, request):
                        speech_requests.append({'phase': phase, 'sentenceIndex': request['sentenceIndex'],
                            'emotion': request['emotion'], 'speechEmotion': request.get('speechEmotion'),
                            'text': request['text']})
                        return provider.stream(request)
                self.trace = Trace()
            return self.trace

        def status(self, slot):
            return self.registry.status(slot)

        def reply_options(self):
            return self.registry.reply_options()

        async def aclose(self):
            try:
                await self.registry.aclose()
            finally:
                await self.client.aclose()

    class Worker:
        def __init__(self, pcm, rate, channels):
            self.pcm, self.rate, self.channels = pcm, rate, channels
            self.latest = self.result = None
            self.cancelled = self.stopped = False
            self.thread = get_ident()
            workers.append(self)

        def consumed(self, frames, *, complete=False):
            total = len(self.pcm) // (self.channels * 2)
            self.latest = RenderSnapshot(frames, total, frames * 2, self.rate * 2,
                total - frames, frames == total)
            if complete:
                self.stopped = True
                self.result = PlaybackOutcome(True, 'played', self.latest)

        def cancel(self):
            self.cancelled = True

        def close(self, timeout=2):
            self.cancelled = self.stopped = True
            return True

    class Proxy(QObject):
        failed = Signal(str)
        closed = Signal()

        def __init__(self):
            super().__init__()
            self.events = []

        def send_playback_event(self, event):
            validate_playback_event(event)
            self.events.append(event)
            return True

    deadline = time.monotonic() + 20
    def wait(predicate):
        while not predicate():
            if time.monotonic() >= deadline:
                raise RuntimeError('The bounded native voice fixture did not settle.')
            app.processEvents()
            time.sleep(.002)
        app.processEvents()

    def send(text):
        window.input.setPlainText(text)
        assert window.send()

    window = player = relay = proxy = None
    result = {'valid': False, 'checks': checks, 'provider_fixture': True, 'device_fixture': True,
        'real_provider_contacted': False, 'physical_audio_verified': False,
        'full_conversation_parity': False, 'release_accepted': False}
    try:
        player = WasapiPcmPlayer(worker_factory=Worker)
        proxy = Proxy()
        relay = AvatarPlaybackRelay(player, proxy)
        window = ChatWindow(AppPaths(data), registry_factory=OwnedRegistry, player=player, relay=relay)
        window.show()
        app.processEvents()
        checks['opening_and_voice_opt_in_are_lazy'] = (not window.voice_checkbox.isChecked()
            and not requests and not workers and not data.joinpath('settings.json').exists())
        window.voice_checkbox.setChecked(True)
        checks['voice_toggle_opens_no_device'] = not workers and not requests
        send('First voice fixture question')
        wait(lambda: len(workers) == 1 and len(requests) == 2 and window._active.text.endswith('Fixture continuation. '))
        checks['early_voice_while_llm_streams'] = (not gates[0].is_set() and len(speech_requests) == 1
            and not window._active.future.done() and not any(event['type'] == 'conversation_done'
                for event in window._active.metadata))
        gates[0].set()
        wait(lambda: any(event['type'] == 'conversation_done' for event in window._active.metadata))
        checks['generation_continues_while_device_owned'] = (len(workers) == 1
            and not workers[0].stopped and window._active.text.strip() == 'Fixture reaction. Fixture continuation.'
            and window.active_turn is not None and not window.send_button.isEnabled())
        checks['staged_context_and_deduplication'] = (len(window._active.parts) == 2
            and window._active.text.count('Fixture reaction.') == 1
            and requests[1]['body']['messages'][-1] == {'role': 'user', 'content': 'First voice fixture question'}
            and 'Fixture reaction.' in requests[1]['body']['messages'][0]['content'])
        packet = window.speech.packet
        first = workers[0]
        checks['real_wav_decode_and_prepared_rhythm'] = (packet.pcm == b'\x01\x02' * 2400
            and packet.sample_rate == 24000 and packet.channels == 1 and packet.cue['rhythm']['envelope'])
        total = len(first.pcm) // 2
        checks['final_pause_is_actual_pcm'] = (total > 2400 and first.pcm.endswith(bytes(4800))
            and packet.pause_after_ms == 200)
        first.consumed(total - 1)
        player._poll()
        checks['voice_and_pause_need_final_frame'] = (window.active_turn is not None
            and not window._history and len(speech_requests) == 1)
        first.consumed(total)
        player._poll()
        checks['drain_without_native_cleanup_is_not_speech'] = (window.active_turn is not None
            and len(speech_requests) == 1 and not any(event['type'] == 'speech_played'
                for event in window._active.metadata))
        first.consumed(total, complete=True)
        player._poll()
        wait(lambda: len(workers) == 2)
        checks['sequential_requests_keep_sentence_and_tone_ownership'] = (
            [value['sentenceIndex'] for value in speech_requests] == [0, 1]
            and [value['emotion'] for value in speech_requests] == ['sayang', 'kagum']
            and speech_requests[1]['speechEmotion'] == 'excited'
            and speech_requests[1]['text'] == 'Fixture continuation.')
        workers[1].consumed(len(workers[1].pcm) // 2, complete=True)
        player._poll()
        wait(lambda: window.active_turn is None)
        events = window._bubbles[-1].reply_events
        finishes = [event for event in proxy.events if event['operation'] == 'finish']
        checks['playback_completion_and_avatar_relay'] = (len([event for event in events
            if event['type'] == 'speech_played']) == 2 and any(event['type'] == 'speech_done'
            and event['played'] and event['playedSegments'] == 2 for event in events)
            and len(finishes) == 2 and all(event['played'] for event in finishes)
            and len(window._history) == 2)
        send('Muted voice fixture question')
        wait(lambda: len(workers) == 3 and len(requests) == 4)
        muted, mailbox = workers[2], window._active.mailbox
        window.voice_checkbox.setChecked(False)
        window.voice_checkbox.setChecked(True)
        gates[1].set()
        wait(lambda: window._active.future.done())
        checks['mute_latches_and_retains_stopping_native_owner'] = (mailbox.voice_muted
            and muted.cancelled and window.active_turn is not None and len(workers) == 3)
        muted.consumed(len(muted.pcm) // 2, complete=True)
        player._poll()
        wait(lambda: window.active_turn is None)
        checks['late_muted_success_never_becomes_speech'] = (window.status.text() == window.labels['muted']
            and not any(event['type'] == 'speech_played' for event in window._bubbles[-1].reply_events)
            and len(speech_requests) == 3 and len(window._history) == 4)
        send('Cancelled voice fixture question')
        wait(lambda: len(workers) == 4 and len(requests) == 6)
        cancelled = workers[3]
        assert window.cancel()
        gates[2].set()
        wait(lambda: window._active.future.done())
        checks['cancel_keeps_turn_until_native_owner_stops'] = (cancelled.cancelled
            and window.active_turn is not None and len(window._history) == 4)
        cancelled.consumed(len(cancelled.pcm) // 2, complete=True)
        player._poll()
        wait(lambda: window.active_turn is None)
        checks['cancelled_turn_and_stale_success_are_fenced'] = (window.status.text() == window.labels['cancelled']
            and len(window._history) == 4 and len(speech_requests) == 4)
        checks['io_and_qt_owners_are_separate'] = (bool(provider_threads)
            and all(thread != gui_thread for thread in provider_threads)
            and all(worker.thread == gui_thread for worker in workers))
        checks['all_provider_and_device_owners_closed'] = (len(clients) == 3 and len(streams) == 6
            and len(sockets) == 4 and all(client.is_closed for client in clients)
            and all(stream.closed for stream in streams) and all(socket.closed for socket in sockets)
            and all(worker.stopped for worker in workers))
        result['valid'] = all(bool(value) for value in checks.values())
    except (Exception, AssertionError):
        result['code'] = 'voice_fixture_failed'
    finally:
        for gate in gates:
            gate.set()
        if window is not None:
            result['owned_worker_stopped'] = window.shutdown(timeout=3)
            result['native_window_closed'] = not window.isVisible()
        if relay is not None:
            relay.close()
        if player is not None:
            result['owned_device_workers_stopped'] = player.close(timeout=3)
        result['valid'] = (result['valid'] and result.get('owned_worker_stopped', False)
            and result.get('native_window_closed', False) and result.get('owned_device_workers_stopped', False))
        result['stage_requests'] = len(requests)
        result['speech_requests'] = len(speech_requests)
        result['codec'] = 'PyAV WAV to PCM16'
        # Boolean checks keep PCM, dialogue, credentials and rhythm out of reports.
        result['checks'] = {key: bool(value) for key, value in checks.items()}
        with _pin_cache(report.parent, create=True):
            with report.open('x', encoding='utf-8') as output:
                json.dump(result, output, indent=2)
    return result
