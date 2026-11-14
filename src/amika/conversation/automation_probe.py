"""Native reflection/readiness integration using owned provider/audio fixtures."""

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


def run_automation_probe(data, report):
    """Use fresh explicit .local paths; no physical worker or normal settings."""
    data, report = _selection(data, report)
    app = QApplication.instance() or QApplication(['amika-automation-probe'])
    gui_thread = get_ident()
    now = [0.0]
    requests, reflections, clients, streams, sockets, workers = [], [], [], [], [], []
    provider_threads = []
    decisions = [
        {'action': 'GUIDE', 'hint': 'Give one useful practical detail privately.',
            'plan': ['Allow room for a response.']},
        {'action': 'SPEAK', 'topic': 'Musik santai', 'cue': 'Ask which music helps the listener relax.'},
        {'action': 'SPEAK', 'topic': 'Ide perjalanan', 'cue': 'Ask which destination the listener would enjoy.'},
        {'action': 'SPEAK', 'topic': 'Obsolete topic', 'cue': 'This cancelled cue must never become speech.'},
    ]
    held_decision = Event()
    checks = {}
    audio = _wav()
    document = empty_settings()
    document['profiles']['chatFixture'] = {'adapter': 'openaiCompatible',
        'baseUrl': 'https://provider.test/v1', 'flags': {'supportsJsonMode': True}}
    document['profiles']['voiceFixture'] = {'adapter': 'fishAudio', 'baseUrl': 'wss://voice.test/v1/tts'}
    document['slots']['llm'] = {'profile': 'chatFixture', 'model': 'fixture-chat'}
    document['slots']['reflection'] = {'profile': 'chatFixture', 'model': 'fixture-reflection'}
    document['slots']['tts'] = {'profile': 'voiceFixture', 'model': 'fixture-voice',
        'params': {'format': 'wav', 'expression': {'mergeShortSentences': {'enabled': False}}}}

    class Bytes(httpx.AsyncByteStream):
        def __init__(self, raw, *, held=False):
            self.raw, self.held, self.closed = raw, held, False
            streams.append(self)

        async def __aiter__(self):
            if self.held:
                while not held_decision.is_set():
                    await asyncio.sleep(.005)
            for index in range(0, len(self.raw), 11):
                value = {'choices': [{'delta': {'content': self.raw[index:index + 11]}}]}
                yield ('data: ' + json.dumps(value) + '\n\n').encode('utf-8')
                await asyncio.sleep(0)
            yield b'data: [DONE]\n\n'

        async def aclose(self):
            self.closed = True

    class Socket:
        def __init__(self):
            self.closed, self.sent = False, []
            sockets.append(self)

        async def __aenter__(self):
            provider_threads.append(get_ident())
            return self

        async def __aexit__(self, *args):
            self.closed = True

        async def send(self, raw):
            self.sent.append(msgpack.unpackb(raw, raw=False))

        async def __aiter__(self):
            for index in range(0, len(audio), 137):
                yield msgpack.packb({'event': 'audio', 'audio': audio[index:index + 137]}, use_bin_type=True)
                await asyncio.sleep(0)
            yield msgpack.packb({'event': 'finish', 'reason': 'stop'}, use_bin_type=True)

    class OwnedRegistry:
        def __init__(self):
            async def handle(request):
                provider_threads.append(get_ident())
                body = json.loads(request.content)
                if body['model'] == 'fixture-reflection':
                    number = len(reflections)
                    reflections.append(body)
                    raw, held = json.dumps(decisions[number]), number == 3
                    stage = 'reflection'
                else:
                    stage = 'surface' if body.get('max_tokens') == 256 else 'deep'
                    user = body['messages'][-1]
                    if stage == 'surface':
                        raw = json.dumps({'status': 'ok', 'mode': 'say+think', 'segments': [
                            {'emotion': 'sayang', 'register': 'casual', 'text': 'Fixture reaction.'}]})
                    elif user['role'] == 'user':
                        first = user['content'] == 'First fixture message'
                        raw = json.dumps({'segments': [{'emotion': 'kagum', 'register': 'serious',
                            'text': 'Fixture reaction. Useful fixture answer.' if first
                                else 'Fixture reaction. A new fixture detail.'}],
                            **({'reflectionRequest': 'Add useful direction privately.'} if first else {})})
                    else:
                        text = 'Which music helps you relax?' if len(reflections) == 2 else 'Which destination would you enjoy?'
                        raw = json.dumps({'segments': [{'emotion': 'penasaran', 'register': 'casual', 'text': text}]})
                    held = False
                requests.append({'stage': stage, 'body': body})
                return httpx.Response(200, headers={'content-type': 'text/event-stream'}, stream=Bytes(raw, held=held))
            self.client = httpx.AsyncClient(transport=httpx.MockTransport(handle))
            clients.append(self.client)
            self.registry = ProviderRegistry(document, None, client=self.client,
                ws_connect=lambda *args, **kwargs: Socket())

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
                raise RuntimeError('The bounded native automation fixture did not settle.')
            app.processEvents()
            time.sleep(.002)
        app.processEvents()

    def send(text):
        window.input.setPlainText(text)
        assert window.send()

    def finish_voice():
        worker = player.worker
        assert worker is not None
        worker.consumed(len(worker.pcm) // 2, complete=True)
        player._poll()

    window = player = relay = proxy = None
    result = {'valid': False, 'checks': checks, 'provider_fixture': True, 'device_fixture': True,
        'real_provider_contacted': False, 'physical_audio_verified': False,
        'full_conversation_parity': False, 'release_accepted': False}
    try:
        player = WasapiPcmPlayer(worker_factory=Worker)
        proxy = Proxy()
        relay = AvatarPlaybackRelay(player, proxy)
        window = ChatWindow(AppPaths(data), registry_factory=OwnedRegistry,
            player=player, relay=relay, automation_clock=lambda: now[0])
        window.show()
        app.processEvents()
        checks['opening_is_lazy_and_automation_defaults_off'] = (not requests and not workers and not clients
            and not window.automation.checkbox.isChecked() and not window.voice_checkbox.isChecked()
            and not data.joinpath('settings.json').exists())
        window.automation.checkbox.setChecked(True)
        window._poll()
        checks['voice_readiness_is_independent_of_microphone'] = not requests and not workers and not clients
        window.voice_checkbox.setChecked(True)
        wait(lambda: all(window.automation.available.values()) and window.automation._job is None)
        now[0] = 29.999
        window._poll()
        checks['quiet_delay_never_starts_early'] = not requests and not workers
        now[0] = 30.0
        # A real user message wins over the pending quiet invitation.
        send('First fixture message')
        wait(lambda: len(workers) == 1 and any(event['type'] == 'conversation_done'
            for event in window._active.metadata))
        ordinary_turn = window.active_turn
        now[0] = 120.0
        window._poll()
        first = player.worker
        first.consumed(len(first.pcm) // 2)
        player._poll()
        checks['requested_reflection_waits_for_device_cleanup'] = (not reflections
            and window.active_turn == ordinary_turn and not window._history)
        finish_voice()
        wait(lambda: len(workers) == 2)
        final = player.worker
        final.consumed(len(final.pcm) // 2 - 1)
        player._poll()
        checks['final_pause_precedes_reflection_admission'] = not reflections and window.active_turn == ordinary_turn
        finish_voice()
        wait(lambda: len(reflections) == 1 and window.automation._job is None and window.active_turn is None)
        guidance = window.automation.guidance()
        checks['guide_is_private_and_does_not_speak'] = (guidance['hint'] == decisions[0]['hint']
            and tuple(guidance['plan']) == tuple(decisions[0]['plan']) and len(workers) == 2
            and decisions[0]['hint'] not in ''.join(item['content'] for item in window._history)
            and json.loads(reflections[0]['messages'][-1]['content'])['trigger'] == 'reflection')
        send('Second fixture message')
        wait(lambda: len(workers) == 3 and len([item for item in requests if item['stage'] == 'deep']) == 2)
        normal = [item for item in requests if item['stage'] in ('surface', 'deep')]
        checks['private_hint_enters_only_deep_context'] = (decisions[0]['hint'] not in normal[2]['body']['messages'][0]['content']
            and decisions[0]['hint'] in normal[3]['body']['messages'][0]['content'])
        finish_voice()
        wait(lambda: len(workers) == 4)
        finish_voice()
        wait(lambda: window.active_turn is None)
        guidance = window.automation.guidance()
        checks['hint_consumes_once_and_plan_survives'] = not guidance['hint'] and tuple(guidance['plan']) == tuple(decisions[0]['plan'])
        now[0] += 29.999
        window._poll()
        checks['idle_delay_starts_after_playback_release'] = len(reflections) == 1
        now[0] += .001
        window._poll()
        wait(lambda: len(workers) == 5 and window._active is not None)
        proactive = window._active
        body = [item['body'] for item in requests if item['stage'] == 'deep'][-1]
        checks['speak_uses_fresh_assistant_turn_without_fake_user'] = (proactive.command.operation == 'proactive_chat'
            and proactive.command.command_id != ordinary_turn and proactive.user_text == ''
            and body['messages'][-1]['role'] == 'assistant'
            and decisions[1]['cue'] in body['messages'][0]['content']
            and len([item for item in body['messages'] if item['role'] == 'user']) == 2)
        now[0] += 90
        window._poll()
        checks['generation_without_playback_cannot_increment_unanswered'] = (
            window.automation.policy.status(window.automation.session_id, now[0])['unanswered'] == 0
            and len(reflections) == 2)
        finish_voice()
        wait(lambda: window.active_turn is None)
        checks['only_played_voice_adds_one_unanswered_turn'] = (
            window.automation.policy.status(window.automation.session_id, now[0])['unanswered'] == 1
            and len(window._history) == 5 and len([item for item in window._history if item['role'] == 'user']) == 2)
        now[0] += 30
        window._poll()
        wait(lambda: len(workers) == 6)
        finish_voice()
        wait(lambda: window.active_turn is None)
        now[0] += 300
        window._poll()
        checks['two_played_unanswered_turns_stop_automatic_work'] = (
            window.automation.policy.status(window.automation.session_id, now[0])['unanswered'] == 2
            and len(reflections) == 3 and len(workers) == 6)
        window.input.setPlainText('Fresh user activity')
        window.input.clear()
        now[0] += 30
        window._poll()
        wait(lambda: len(reflections) == 4)
        window.input.setPlainText('Cancel the pending private decision')
        held_decision.set()
        wait(lambda: window.automation._job is None)
        now[0] += 90
        window._poll()
        checks['typing_cancels_decision_and_fences_late_speech'] = (len(workers) == 6
            and window.active_turn is None and len(window._history) == 6
            and window.input.toPlainText() == 'Cancel the pending private decision')
        checks['native_avatar_uses_same_played_clock'] = (len([event for event in proxy.events
            if event['operation'] == 'finish' and event['played']]) == 6
            and all(worker.pcm.endswith(bytes(4800)) for worker in workers))
        checks['provider_io_and_gui_owners_are_separate'] = (bool(provider_threads)
            and all(thread != gui_thread for thread in provider_threads)
            and all(worker.thread == gui_thread for worker in workers))
        checks['all_provider_and_device_owners_closed'] = (all(client.is_closed for client in clients)
            and all(stream.closed for stream in streams) and all(socket.closed for socket in sockets)
            and all(worker.stopped for worker in workers))
        result['valid'] = all(bool(value) for value in checks.values())
    except (Exception, AssertionError):
        result['code'] = 'automation_fixture_failed'
    finally:
        held_decision.set()
        if window is not None:
            result['owned_workers_stopped'] = window.shutdown(timeout=3)
            result['native_window_closed'] = not window.isVisible()
        if relay is not None:
            relay.close()
        if player is not None:
            result['owned_device_workers_stopped'] = player.close(timeout=3)
        result['valid'] = (result['valid'] and result.get('owned_workers_stopped', False)
            and result.get('native_window_closed', False) and result.get('owned_device_workers_stopped', False))
        result['reflection_requests'] = len(reflections)
        result['stage_requests'] = len(requests) - len(reflections)
        result['speech_requests'] = len(sockets)
        result['checks'] = {key: bool(value) for key, value in checks.items()}
        with _pin_cache(report.parent, create=True):
            with report.open('x', encoding='utf-8') as output:
                json.dump(result, output, indent=2)
    return result
