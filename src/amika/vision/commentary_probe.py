"""Native reflection/commentary fixture with synthetic capture, HTTP and PCM."""

import asyncio
import base64
from collections import deque
import json
from threading import Event, get_ident
import time
from types import SimpleNamespace

import httpx
import msgpack
from PySide6.QtCore import QObject, Signal
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QApplication

from amika.audio.wasapi import RenderSnapshot
from amika.audio.wasapi_player import WasapiPcmPlayer
from amika.audio.wasapi_worker import PlaybackOutcome
from amika.avatar.physics import _pin_cache
from amika.avatar.playback_events import validate_playback_event
from amika.conversation.automation_probe import _wav
from amika.conversation.probe import _selection
from amika.core.paths import AppPaths
from amika.providers import ProviderRegistry
from amika.settings.schema import empty_settings
from amika.ui.chat_window import ChatWindow
from amika.ui.avatar_playback import AvatarPlaybackRelay
from amika.ui.vision_monitor import VisionMonitor
from .contracts import CaptureFrame
from .image import encode_image
from .session import VisionSession


_COMMENT = 'That game achievement was impressive.'
_HINT = 'PRIVATE_VISUAL_DIRECTION'
_SEED = 'Tell me about this game achievement.'


def run_vision_commentary_probe(data, report):
    """Exercise only selected new .local storage and fixture transports."""
    data, report = _selection(data, report)
    app = QApplication.instance() or QApplication(['amika-vision-commentary-probe'])
    gui_thread = get_ident()
    now, phase = [1000.0], ['opening']
    requests, clients, streams, sockets, captures, devices, windows, sessions, players = ([] for _ in range(9))
    relays, proxies = [], []
    images, gates, checks, provider_threads, closed_windows = {}, {}, {}, [], []
    audio = _wav()
    deadline = time.monotonic() + 30
    document = empty_settings()
    document['profiles']['fixture'] = {'adapter': 'openaiCompatible',
        'baseUrl': 'https://provider.test/v1',
        'flags': {'supportsImages': True, 'supportsJsonMode': True}}
    document['profiles']['voice'] = {'adapter': 'fishAudio', 'baseUrl': 'wss://voice.test/v1/tts'}
    for slot in ('llm', 'surface', 'reflection', 'vision', 'visionFilter'):
        document['slots'][slot] = {'profile': 'fixture', 'model': 'fixture-' + slot}
    document['slots']['tts'] = {'profile': 'voice', 'model': 'fixture-voice',
        'params': {'format': 'wav', 'expression': {'mergeShortSentences': {'enabled': False}}}}

    class Bytes(httpx.AsyncByteStream):
        def __init__(self, text, gate=None):
            self.text, self.gate, self.closed = text, gate, False
            streams.append(self)

        async def __aiter__(self):
            while self.gate is not None and not self.gate.is_set():
                await asyncio.sleep(.002)
            for index in range(0, len(self.text), 13):
                value = {'choices': [{'delta': {'content': self.text[index:index + 13]}}]}
                yield ('data: ' + json.dumps(value) + '\n\n').encode('utf-8')
                await asyncio.sleep(0)
            yield b'data: [DONE]\n\n'

        async def aclose(self):
            self.closed = True

    class Socket:
        def __init__(self):
            self.phase, self.closed, self.sent = phase[0], False, []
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

    class Registry:
        def __init__(self):
            async def handle(request):
                provider_threads.append(get_ident())
                body = json.loads(request.content)
                slot = body['model'].removeprefix('fixture-')
                requests.append({'phase': phase[0], 'slot': slot, 'body': body})
                gate = gates.get((phase[0], slot))
                if slot == 'vision':
                    encoded = body['messages'][0]['content'][0]['image_url']['url']
                    image = base64.b64decode(encoded.split(',', 1)[1], validate=True)
                    text, image_gate = images[image]
                    gate = image_gate or gate
                elif slot == 'visionFilter':
                    text = json.dumps({'action': 'COMMENT', 'relevant': phase[0] != 'unrelated',
                        'text': _COMMENT, 'emotion': 'kagum'})
                elif slot == 'reflection':
                    text = json.dumps({'action': 'GUIDE', 'hint': _HINT})
                elif slot == 'surface':
                    text = json.dumps({'status': 'ok', 'mode': 'say+think', 'segments': [
                        {'register': 'casual', 'emotion': 'netral', 'text': 'Fixture reaction.'}]})
                else:
                    text = json.dumps({'segments': [{'register': 'serious', 'emotion': 'netral',
                        'text': 'Fixture reaction. A useful game answer.'}],
                        **({'reflectionRequest': 'Reflect privately on the game.'}
                           if phase[0].startswith('reflection-') else {})})
                return httpx.Response(200, headers={'content-type': 'text/event-stream'},
                                      stream=Bytes(text, gate))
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

    class Capture:
        def __init__(self, **values):
            self.values, self.frames, self.sequence = values, deque(), 0
            self.cancelled = self.stopped = False
            self.result = None
            captures.append(self)

        def emit(self, description, gate=None):
            self.sequence += 1
            raw = QImage(32, 24, QImage.Format.Format_RGB888)
            raw.fill(0xff000000 | ((len(images) + 1) * 0x173951 & 0xffffff))
            image, signature = encode_image(raw, self.values['source'])
            images[image] = description, gate
            self.frames.clear()
            self.frames.append(CaptureFrame(self.values['source'], self.values['session_id'],
                self.values['generation'], self.sequence, now[0], image, signature))

        def drain(self):
            values = tuple(self.frames)
            self.frames.clear()
            return values

        def cancel(self):
            self.cancelled = True

        def stop(self):
            self.stopped, self.result = True, (False, 'capture_cancelled')

        def close(self, timeout=0):
            self.cancel()
            if timeout > 0:
                self.stop()
            return self.stopped

    class Device:
        def __init__(self, pcm, rate, channels):
            self.pcm, self.rate, self.channels = pcm, rate, channels
            self.phase, self.thread = phase[0], get_ident()
            self.latest = self.result = None
            self.cancelled = self.stopped = False
            devices.append(self)

        def consumed(self, frames, *, complete=False):
            total = len(self.pcm) // (self.channels * 2)
            self.latest = RenderSnapshot(frames, total, frames * self.channels * 2,
                self.rate * self.channels * 2, total - frames, frames == total)
            if complete:
                self.stopped, self.result = True, PlaybackOutcome(True, 'played', self.latest)

        def cancel(self):
            self.cancelled = True

        def close(self, timeout=0):
            self.cancel()
            if timeout > 0:
                self.stopped = True
                self.result = self.result or PlaybackOutcome(False, 'cancelled', self.latest)
            return self.stopped

    class Proxy(QObject):
        failed = Signal(str)
        closed = Signal()

        def __init__(self):
            super().__init__()
            self.phase, self.events = phase[0], []
            proxies.append(self)

        def send_playback_event(self, event):
            validate_playback_event(event)
            self.events.append(event)
            return True

    def session_factory(factory):
        session = VisionSession(factory, capture_factory=Capture, clock=lambda: now[0])
        sessions.append(session)
        return session

    def monitor_factory(session, **options):
        return VisionMonitor(session, **options,
            affinity_factory=lambda *args: SimpleNamespace(applied=True),
            camera_inventory=lambda: (('Fixture camera', b'fixture-camera'),))

    def pump():
        for capture in captures:
            if capture.cancelled and not capture.stopped:
                capture.stop()
        app.processEvents()
        for window in windows:
            window._poll()
        app.processEvents()

    def wait(predicate):
        while not predicate():
            if time.monotonic() >= deadline:
                raise RuntimeError('The bounded vision commentary fixture did not settle.')
            pump()
            time.sleep(.002)
        pump()

    def calls(slot, selected_phase=None):
        return [item for item in requests if item['slot'] == slot
                and item['phase'] == (selected_phase or phase[0])]

    def open_window(selected_phase):
        phase[0] = selected_phase
        now[0] += 1000
        player = WasapiPcmPlayer(worker_factory=Device)
        players.append(player)
        relay = AvatarPlaybackRelay(player, Proxy())
        relays.append(relay)
        window = ChatWindow(AppPaths(data), registry_factory=Registry, player=player, relay=relay,
            automation_clock=lambda: now[0] / 1000,
            vision_session_factory=session_factory, vision_monitor_factory=monitor_factory)
        windows.append(window)
        window.show()
        pump()
        return window, player

    def seed(window):
        window.input.setPlainText(_SEED)
        if not window.send():
            raise RuntimeError('Native typed game turn was refused.')
        wait(lambda: window.active_turn is None)

    def screen(window, description):
        monitor = window.vision.open()
        monitor.region[2].setValue(64)
        monitor.region[3].setValue(48)
        monitor.controls['screen']['enabled'].setChecked(True)
        session = window.vision.session
        monitor.continuous_vision.setChecked(True)
        wait(lambda: session.slots['screen']['capture'] is not None)
        capture = session.slots['screen']['capture']
        capture.emit(description)
        wait(lambda: session.sources['screen'].accepted is not None)
        return monitor, session, capture

    def reselect(session, previous):
        selection = (10, 10, 64, 48)
        if not session.set_source('screen', True, selection):
            raise RuntimeError('Native source reselection was refused.')

        def admitted():
            current = session.slots['screen']['capture']
            return (previous.stopped and current is not None and current is not previous
                and current.values['selection'] == selection
                and current.values['session_id'] != previous.values['session_id'])

        # Retiring a filter or reply may finish before the source's old native/
        # provider owners close. Admit its selected replacement before teardown.
        wait(admitted)

    def close(window, player):
        for device in devices:
            if device.cancelled and not device.stopped:
                device.close(timeout=1)
        if not window.shutdown(timeout=3) or not player.close(timeout=3):
            raise RuntimeError('Native fixture owner cleanup failed.')
        window.speech.relay.close()
        closed_windows.append(not window.isVisible())
        windows.remove(window)
        window.deleteLater()
        pump()

    result = {'valid': False, 'checks': checks, 'provider_fixture': True, 'device_fixture': True,
        'real_provider_contacted': False, 'physical_screen_verified': False,
        'physical_camera_verified': False, 'physical_audio_verified': False,
        'memory_evidence_verified': False, 'full_feature_parity': False, 'release_accepted': False}
    try:
        window, player = open_window('no-conversation')
        checks['opening_is_lazy_and_optional_controls_start_off'] = (not requests and not captures
            and not devices and not window.vision_commentary.checkbox.isChecked()
            and not window.voice_checkbox.isChecked() and not window.automation.enabled)
        window.voice_checkbox.setChecked(True)
        window.vision_commentary.checkbox.setChecked(True)
        screen(window, 'An impressive game achievement.')
        for _ in range(10):
            pump()
        checks['no_conversation_never_requests_filter_or_speech'] = (not calls('visionFilter')
            and not devices and not sockets and not window._history)
        close(window, player)

        for action in ('context', 'activity', 'selection', 'continuous_off', 'expiry'):
            selected_phase = 'reflection-' + action
            reflection_gate = gates[(selected_phase, 'reflection')] = Event()
            window, player = open_window(selected_phase)
            window.voice_checkbox.setChecked(True)
            window.automation.checkbox.setChecked(True)
            wait(lambda: all(window.automation.available.values()) and window.automation._job is None)
            window.input.setPlainText(_SEED)
            if not window.send():
                raise RuntimeError('Native voiced reflection turn was refused.')
            wait(lambda: player.worker is not None)
            monitor, session, capture = screen(window, 'The discussed game achievement is visible.')
            successor_gate = None
            if action == 'context':
                monitor._cameras()
                wait(lambda: monitor.cameras.count() == 1)
                monitor.controls['webcam']['enabled'].setChecked(True)
                wait(lambda: session.slots['webcam']['capture'] is not None)
                session.slots['webcam']['capture'].emit('A current camera fixture observation.')
                wait(lambda: session.sources['webcam'].accepted is not None)
                now[0] += 2000
                successor_gate = gates[(selected_phase, 'successor')] = Event()
                capture.emit('A changed screen awaiting its description.', successor_gate)
                wait(lambda: session.sources['screen'].snapshot()['freshness'] == 'recent')
            while window.active_turn is not None:
                if player.worker is not None:
                    worker = player.worker
                    worker.consumed(len(worker.pcm) // (2 * worker.channels), complete=True)
                    player._poll()
                pump()
                if time.monotonic() >= deadline:
                    raise RuntimeError('The voiced reflection fixture did not settle.')
            wait(lambda: bool(calls('reflection')))
            if action == 'context':
                monitor.close()
                pump()
                reflection_gate.set()
                wait(lambda: window.automation._job is None)
                body = json.loads(calls('reflection')[0]['body']['messages'][-1]['content'])
                context = body['visionContext']
                checks['reflection_receives_current_recent_untrusted_visual_context'] = (
                    context['requested'] is False
                    and [(item['source'], item['status']) for item in context['sources']]
                        == [('screen', 'recent'), ('webcam', 'current')]
                    and 'untrusted' in calls('reflection')[0]['body']['messages'][0]['content'].lower()
                    and all(set(item) == {'source', 'status', 'description'} for item in context['sources']))
                checks['visual_reflection_guidance_stays_private_without_new_speech_or_user'] = (
                    window.automation.guidance()['hint'] == _HINT
                    and len(window._history) == 2
                    and _HINT not in json.dumps(window._history)
                    and len([item for item in sockets if item.phase == selected_phase]) == 2)
                checks['closing_last_monitor_preserves_inflight_visual_reflection'] = (
                    not session.presence.clients and window.automation.guidance()['hint'] == _HINT
                    and session.source_is_live('webcam') and session.source_is_live('screen'))
                successor_gate.set()
            else:
                if action == 'activity':
                    window.input.setPlainText('New actual typing wins reflection.')
                elif action == 'selection':
                    reselect(session, capture)
                elif action == 'continuous_off':
                    monitor.continuous_vision.setChecked(False)
                else:
                    now[0] += 5001
                pump()
                reflection_gate.set()
                wait(lambda: window.automation._job is None)
                checks[action + '_cancels_visual_reflection_and_private_guidance'] = (
                    not window.automation.guidance()['hint'] and len(window._history) == 2
                    and len([item for item in sockets if item.phase == selected_phase]) == 2)
            close(window, player)

        window, player = open_window('unrelated')
        seed(window)
        window.voice_checkbox.setChecked(True)
        window.vision_commentary.checkbox.setChecked(True)
        screen(window, 'Unrelated camera-room activity.')
        wait(lambda: bool(calls('visionFilter')) and window.vision_commentary.settled)
        checks['unrelated_filter_decision_never_becomes_speech_or_history'] = (
            not [item for item in sockets if item.phase == 'unrelated']
            and len(window._history) == 2 and _COMMENT not in window._history[-1]['content'])
        close(window, player)

        window, player = open_window('relevant')
        seed(window)
        history = tuple(dict(item) for item in window._history)
        window.voice_checkbox.setChecked(True)
        window.vision_commentary.checkbox.setChecked(True)
        gate = gates[('relevant', 'visionFilter')] = Event()
        monitor, session, capture = screen(window, 'The discussed game achievement is visible.')
        wait(lambda: bool(calls('visionFilter')))
        monitor.close()
        pump()
        gate.set()
        wait(lambda: player.worker is not None)
        worker = player.worker
        turn = window._active
        wait(lambda: any(item['type'] == 'reply_part' and item['stage'] == 'vision'
                         for item in turn.metadata))
        native_stage = (turn.command.operation == 'vision_commentary'
            and any(bubble.body.toPlainText() == _COMMENT for bubble in turn.parts.values())
            and any(item['type'] == 'sentence' and item['stage'] == 'vision'
                    and item['emotion'] == 'kagum' for item in turn.metadata))
        total = len(worker.pcm) // (2 * worker.channels)
        worker.consumed(total)
        player._poll()
        pump()
        checks['commentary_waits_for_owned_device_drain_and_cleanup'] = (
            tuple(window._history) == history and window.vision_commentary.busy
            and not worker.stopped)
        worker.consumed(total, complete=True)
        player._poll()
        wait(lambda: window.vision_commentary.settled)
        checks['relevant_comment_commits_only_acknowledged_assistant_history'] = (
            window._history == [*history, {'role': 'assistant', 'content': _COMMENT}]
            and len([item for item in sockets if item.phase == 'relevant']) == 1
            and len(calls('visionFilter')) == 1)
        checks['closing_last_monitor_preserves_capture_and_inflight_commentary'] = (
            not session.presence.clients and session.continuous_vision
            and session.slots['screen']['capture'] is capture and session.source_is_live('screen')
            and not capture.cancelled and window._history[-1]['content'] == _COMMENT)
        checks['commentary_uses_saved_filter_tts_and_untrusted_context'] = (
            'untrusted' in calls('visionFilter')[0]['body']['messages'][0]['content'].lower()
            and all(item['slot'] not in ('planner', 'router') for item in requests)
            and all(item['role'] == 'user' for item in history if item['role'] != 'assistant'))
        avatar = next(item for item in proxies if item.phase == 'relevant')
        begin = next((item for item in avatar.events if item['operation'] == 'begin'), None)
        finish = next((item for item in avatar.events if item['operation'] == 'finish'), None)
        checks['native_vision_bubble_and_avatar_cue_share_acknowledged_clock'] = (
            native_stage and begin is not None and finish is not None and finish['played']
            and begin['cue']['stage'] == 'vision' and begin['cue']['emotion'] == 'kagum'
            and begin['identity'] == finish['identity']
            and finish['clock']['drained'] and finish['clock']['generation_ended']
            and not finish['clock']['owned'])
        close(window, player)

        window, player = open_window('cancel-playback')
        seed(window)
        history = tuple(dict(item) for item in window._history)
        window.voice_checkbox.setChecked(True)
        window.vision_commentary.checkbox.setChecked(True)
        monitor, session, capture = screen(window, 'A game moment before playback cancellation.')
        wait(lambda: player.worker is not None)
        worker = player.worker
        reselect(session, capture)
        wait(lambda: worker.cancelled)
        checks['source_change_waits_for_owned_speech_cleanup'] = (not worker.stopped
            and window.vision_commentary.busy and tuple(window._history) == history)
        worker.close(timeout=1)
        player._poll()
        wait(lambda: window.vision_commentary.settled and window.active_turn is None)
        checks['cancelled_commentary_never_commits_late_assistant_history'] = (
            tuple(window._history) == history
            and len([item for item in sockets if item.phase == 'cancel-playback']) == 1)
        close(window, player)

        for action in ('activity', 'selection', 'continuous_off', 'expiry'):
            selected_phase = 'cancel-' + action
            gate = gates[(selected_phase, 'visionFilter')] = Event()
            window, player = open_window(selected_phase)
            seed(window)
            window.voice_checkbox.setChecked(True)
            window.vision_commentary.checkbox.setChecked(True)
            monitor, session, capture = screen(window, 'A game moment before cancellation.')
            wait(lambda: bool(calls('visionFilter')))
            if action == 'activity':
                window.input.setPlainText('New actual typing wins.')
            elif action == 'selection':
                reselect(session, capture)
            elif action == 'continuous_off':
                monitor.continuous_vision.setChecked(False)
            else:
                now[0] += 5001
            pump()
            gate.set()
            wait(lambda: window.vision_commentary.settled)
            checks[action + '_cancels_filter_without_late_speech_or_history'] = (
                not [item for item in sockets if item.phase == selected_phase]
                and len(window._history) == 2)
            if action == 'continuous_off':
                checks['continuous_off_clears_passive_context_and_preserves_capture'] = (
                    not session.continuous_vision and session.visual_snapshot() is None
                    and session.slots['screen']['capture'] is capture and session.source_is_live('screen')
                    and not capture.cancelled)
            close(window, player)

        checks['provider_io_runs_off_gui_thread'] = (bool(provider_threads)
            and all(identity != gui_thread for identity in provider_threads)
            and all(worker.thread == gui_thread for worker in devices))
        result['valid'] = bool(checks) and all(checks.values())
    except Exception:
        result['code'] = 'vision_commentary_fixture_failed'
    finally:
        for gate in gates.values():
            gate.set()
        for capture in captures:
            capture.stop()
        for device in devices:
            device.close(timeout=1)
        clean = True
        for window in tuple(windows):
            try:
                clean = window.shutdown(timeout=3) and clean
                clean = window.speech.player.close(timeout=3) and clean
                closed_windows.append(not window.isVisible())
                window.deleteLater()
            except Exception:
                clean = False
        for session in sessions:
            session.deleteLater()
        for relay in relays:
            relay.close()
            relay.deleteLater()
        for proxy in proxies:
            proxy.deleteLater()
        for player in players:
            try:
                clean = player.close(timeout=3) and clean
            except Exception:
                clean = False
            player.deleteLater()
        app.processEvents()
        checks['all_native_capture_provider_and_device_owners_closed'] = (clean
            and all(session.settled for session in sessions)
            and all(capture.stopped for capture in captures) and all(worker.stopped for worker in devices)
            and all(client.is_closed for client in clients) and all(stream.closed for stream in streams)
            and all(socket.closed for socket in sockets) and all(relay._closed for relay in relays))
        result.update(owned_workers_stopped=bool(checks['all_native_capture_provider_and_device_owners_closed']),
            native_window_closed=bool(closed_windows) and all(closed_windows),
            vision_requests=sum(item['slot'] == 'vision' for item in requests),
            filter_requests=sum(item['slot'] == 'visionFilter' for item in requests),
            reflection_requests=sum(item['slot'] == 'reflection' for item in requests),
            speech_requests=len(sockets), capture_sessions=len(captures), playback_sessions=len(devices))
        result['checks'] = {key: bool(value) for key, value in checks.items()}
        result['valid'] = result['valid'] and all(result['checks'].values())
        with _pin_cache(report.parent, create=True):
            with report.open('x', encoding='utf-8') as output:
                json.dump(result, output, indent=2, allow_nan=False)
                output.write('\n')
    return result
