"""Explicit native PTT supervision with fake capture and deterministic providers."""

import asyncio
from array import array
from collections import deque
from dataclasses import replace
from io import BytesIO
import math
import os
from threading import Event, get_ident
import time
import wave

import pytest
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from amika.audio.wasapi_player import WasapiPcmPlayer
from amika.conversation.proactive import ProactiveConversation
from amika.conversation.voice_input import TranscriptResult
from amika.core.paths import AppPaths
from amika.providers import ProviderError
from amika.ui.avatar_playback import AvatarPlaybackRelay
from amika.ui.chat_window import ChatWindow
from test_avatar_playback_relay import Proxy, Worker
from test_coordinator import deep, surface
from test_voice_chat_gui import audio


os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')


def pcm():
    samples = array('h', (round(math.sin(index * 2 * math.pi * 600 / 16000) * 9000)
        for index in range(12800)))
    return samples.tobytes()


class Capture:
    def __init__(self, seconds, *, push_to_talk):
        assert seconds == 30 and push_to_talk is True
        self.result = None
        self.stopped = False
        self.finishes = self.cancels = self.polls = 0
        self.close_calls = []

    def finish(self):
        self.finishes += 1

    def cancel(self):
        self.cancels += 1

    def poll(self):
        self.polls += 1
        return self.result

    def close(self, timeout=0):
        self.close_calls.append(timeout)
        return self.stopped


class Clock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now


class Script:
    def __init__(self, transcripts=(), *, missing=False, failure=None, cleanup_failure=False, voice=False):
        self.transcripts = deque(transcripts or [{'text': 'Spoken question.'}])
        self.missing = missing
        self.failure = failure
        self.cleanup_failure = cleanup_failure
        self.voice = voice
        self.requests = []
        self.registries = []
        self.started = Event()
        self.release = None
        self.cleanup_started = Event()
        self.cleanup_release = None
        self.cleanup_failed = []

    def factory(self):
        script = self
        class Registry:
            closed = False

            def get(self, role):
                if role == 'stt' and script.missing:
                    return None
                if role == 'reflection' or role == 'tts' and not script.voice:
                    return None
                class Provider:
                    async def transcribe(self, request):
                        script.requests.append({'role': 'stt', 'request': request, 'thread': get_ident()})
                        script.started.set()
                        while script.release is not None and not script.release.is_set():
                            try:
                                await asyncio.sleep(.005)
                            except asyncio.CancelledError:
                                continue  # A late provider must still be fenced by the GUI.
                        if script.failure is not None:
                            raise script.failure
                        return script.transcripts.popleft() if script.transcripts else {'text': 'Later voice.'}

                    async def stream(self, request):
                        script.requests.append({'role': role, 'request': request, 'thread': get_ident()})
                        if role == 'tts':
                            yield {'type': 'audio', 'format': 'wav', 'data': audio()}
                            return
                        yield {'type': 'text', 'delta': surface('think', '') if role == 'surface' else deep('Typed answer.')}
                        yield {'type': 'done'}
                return Provider()

            def reply_options(self):
                return {'tts_available': script.voice, 'tts_params': {}}

            def status(self, role):
                return {'code': 'UNCONFIGURED'}

            async def aclose(self):
                script.cleanup_started.set()
                while script.cleanup_release is not None and not script.cleanup_release.is_set():
                    try:
                        await asyncio.sleep(.005)
                    except asyncio.CancelledError:
                        continue
                self.closed = True
                if script.cleanup_failure:
                    script.cleanup_failed.append(self)
                    raise RuntimeError('private-provider-secret')
        registry = Registry()
        script.registries.append(registry)
        return registry

    def calls(self, role):
        return [value for value in self.requests if value['role'] == role]


@pytest.fixture(scope='module')
def app():
    return QApplication.instance() or QApplication(['voice-input-tests'])


def until(predicate, window, app, timeout=3):
    deadline = time.monotonic() + timeout
    while True:
        window._poll()
        app.processEvents()
        if predicate():
            return
        if time.monotonic() >= deadline:
            raise AssertionError('Native PTT fixture did not settle.')
        QTest.qWait(3)


@pytest.fixture
def chat(tmp_path, app):
    owners = []
    def create(script=None, *, policy=None, shared=None):
        script = script or Script()
        captures = []
        def capture_factory(seconds, *, push_to_talk):
            capture = Capture(seconds, push_to_talk=push_to_talk)
            captures.append(capture)
            return capture
        player = shared if shared is not None else WasapiPcmPlayer(worker_factory=Worker)
        relay = AvatarPlaybackRelay(player, Proxy())
        clock = Clock()
        window = ChatWindow(AppPaths(tmp_path), registry_factory=script.factory,
            player=player, relay=relay, capture_factory=capture_factory,
            conversation_policy=policy, automation_clock=clock)
        owners.append((window, script, captures, player, relay))
        return window, script, captures, clock
    yield create
    for window, script, captures, player, relay in owners:
        if script.release is not None:
            script.release.set()
        if script.cleanup_release is not None:
            script.cleanup_release.set()
        for capture in captures:
            if capture.result is None:
                capture.result = (False, 'capture_cancelled')
            capture.stopped = True
        cleaned = window.shutdown()
        assert cleaned or window._halted or window.voice_input.halted
        assert not window._worker._thread.is_alive()
        assert not window.automation.worker._thread.is_alive()
        relay.close()
        assert player.close()
        window.deleteLater()
        relay.deleteLater()
        player.deleteLater()
    app.processEvents()


def start(window):
    window.voice_input.checkbox.setChecked(True)
    assert window.voice_input.start()


def submit_capture(window, captures, *, value=None, stopped=True):
    capture = captures[-1]
    assert window.voice_input.finish()
    capture.result = (True, pcm()) if value is None else value
    capture.stopped = stopped
    window.voice_input.tick()
    return capture


def test_microphone_defaults_off_and_opening_is_lazy(chat):
    window, script, captures, _ = chat()
    assert not window.voice_input.checkbox.isChecked()
    assert not window.voice_input.start()
    assert window.voice_input.settled and not window.voice_input.busy
    assert script.registries == [] and captures == []
    assert window.speech.player.worker is None


def test_microphone_opt_in_alone_does_not_start_capture_or_transcription(chat):
    window, script, captures, _ = chat()
    window.voice_input.checkbox.setChecked(True)
    window.voice_input.tick()
    assert captures == [] and script.registries == []
    assert window.voice_input.settled


def test_release_finishes_sampling_without_cancelling_it(chat):
    window, script, captures, _ = chat()
    start(window)
    capture = captures[0]
    assert window.voice_input.busy
    assert window.voice_input.finish()
    assert capture.finishes == 1 and capture.cancels == 0
    assert script.calls('stt') == []


def test_transcription_waits_for_capture_result_and_confirmed_cleanup(chat, app):
    window, script, captures, _ = chat()
    start(window)
    capture = submit_capture(window, captures, stopped=False)
    window.voice_input.tick()
    assert script.registries == [] and script.calls('stt') == []
    assert window.voice_input.busy and not window.voice_input.settled
    capture.stopped = True
    until(lambda: script.calls('stt'), window, app)
    until(lambda: window.voice_input.settled and window.active_turn is None, window, app)
    assert window._history[0]['content'] == 'Spoken question.'


def test_admitted_transcript_uses_normal_user_chat_and_wav_worker_request(chat, app):
    window, script, captures, _ = chat()
    gui_thread = get_ident()
    start(window)
    submit_capture(window, captures)
    until(lambda: window.voice_input.settled and window.active_turn is None and len(window._history) == 2,
        window, app)
    assert window._history == [{'role': 'user', 'content': 'Spoken question.'},
        {'role': 'assistant', 'content': 'Typed answer.'}]
    request = script.calls('stt')[0]
    assert request['thread'] != gui_thread
    with wave.open(BytesIO(request['request']['audio']), 'rb') as source:
        assert (source.getframerate(), source.getnchannels(), source.getsampwidth()) == (16000, 1, 2)
        assert source.readframes(source.getnframes()) == pcm()
    assert all(registry.closed for registry in script.registries)
    assert script.calls('tts') == [] and window.speech.player.worker is None


@pytest.mark.parametrize('transcript', [{'text': ''}, {'text': '  '},
    {'text': 'A hallucination.', 'segments': [{'text': 'A hallucination.', 'noSpeechProb': .95}]},
    {'text': 'Thank you.'}])
def test_empty_or_noisy_transcript_does_not_start_chat(chat, app, transcript):
    window, script, captures, _ = chat(Script([transcript]))
    start(window)
    submit_capture(window, captures)
    until(lambda: window.voice_input.settled, window, app)
    assert window._history == [] and window.active_turn is None
    assert script.calls('llm') == []


def test_unconfigured_stt_keeps_typed_chat_available(chat, app):
    window, script, captures, _ = chat(Script(missing=True))
    start(window)
    submit_capture(window, captures)
    until(lambda: window.voice_input.settled, window, app)
    assert script.calls('stt') == [] and window._history == []
    window.input.setPlainText('Typed fallback.')
    assert window.send()
    until(lambda: window.active_turn is None, window, app)
    assert window._history[0]['content'] == 'Typed fallback.'


def test_provider_failure_keeps_typed_chat_available_and_safe_status(chat, app):
    window, script, captures, _ = chat(Script(failure=ProviderError('NETWORK')))
    start(window)
    submit_capture(window, captures)
    until(lambda: window.voice_input.settled, window, app)
    assert script.calls('llm') == [] and window._history == []
    assert not window.voice_input.halted and not window._halted
    assert window.send_button.isEnabled()


@pytest.mark.parametrize('result', [(True, b''), (True, b'odd'), (True, bytes(12800 - 2)),
    (True, bytes(960000 + 2)), (1, b'\0\0' * 6400), (True, bytearray(12800)),
    {'ok': True, 'pcm': b'\0\0' * 6400}, (False, 'private-provider-secret'), None])
def test_invalid_capture_never_reaches_stt(chat, app, result):
    window, script, captures, _ = chat()
    start(window)
    capture = captures[0]
    assert window.voice_input.finish()
    capture.result = result
    capture.stopped = True
    until(lambda: window.voice_input.settled, window, app)
    assert script.registries == [] and script.calls('stt') == [] and window._history == []
    assert 'private-provider-secret' not in window.status.text()


def test_typing_cancels_pending_stt_and_late_transcript_preserves_draft(chat, app):
    script = Script()
    script.release = Event()
    window, _, captures, _ = chat(script)
    start(window)
    submit_capture(window, captures)
    until(script.started.is_set, window, app)
    window.input.setPlainText('Typed draft stays here.')
    script.release.set()
    until(lambda: window.voice_input.settled, window, app)
    assert window.input.toPlainText() == 'Typed draft stays here.'
    assert window._history == [] and window.active_turn is None


def test_send_discards_late_voice_transcript_without_overwriting_typed_turn(chat, app):
    script = Script()
    script.release = Event()
    window, _, captures, _ = chat(script)
    start(window)
    submit_capture(window, captures)
    until(script.started.is_set, window, app)
    window.input.setPlainText('Typed message wins.')
    assert not window.send()  # Wait for the independent STT owner to stop first.
    assert window.input.toPlainText() == 'Typed message wins.'
    script.release.set()
    until(lambda: window.voice_input.settled, window, app)
    assert window.input.toPlainText() == 'Typed message wins.'
    assert window.send()
    until(lambda: window.active_turn is None, window, app)
    assert window._history[0]['content'] == 'Typed message wins.'
    assert not any(message['content'] == 'Spoken question.' for message in window._history)


@pytest.mark.parametrize('action', ['cancel', 'clear', 'mute', 'close'])
def test_user_actions_discard_stale_capture_or_transcript(chat, app, action):
    script = Script()
    script.release = Event()
    window, _, captures, _ = chat(script)
    start(window)
    submit_capture(window, captures)
    until(script.started.is_set, window, app)
    if action == 'cancel':
        window.cancel()
    elif action == 'clear':
        window.clear_chat()
    elif action == 'mute':
        window.voice_input.checkbox.setChecked(False)
    else:
        window.close()
    script.release.set()
    until(lambda: window.voice_input.settled, window, app)
    assert window._history == [] and window.active_turn is None
    if action == 'close':
        until(lambda: window.voice_input.worker_closed, window, app)


def test_capture_cleanup_failure_halts_and_retains_owner(chat, app):
    window, script, captures, _ = chat()
    start(window)
    capture = submit_capture(window, captures, value=(False, 'capture_cleanup_failed'), stopped=False)
    until(lambda: window.voice_input.halted, window, app)
    assert capture in window.voice_input.retained_owners
    assert not window.voice_input.settled and script.registries == []
    assert not window.voice_input.start()
    assert window._halted


def test_hidden_cancelled_future_cleanup_failure_is_retained(chat, app):
    script = Script(cleanup_failure=True)
    script.cleanup_release = Event()
    window, _, captures, _ = chat(script)
    start(window)
    submit_capture(window, captures)
    until(script.cleanup_started.is_set, window, app)
    window.close()
    window.voice_input.tick()
    script.cleanup_release.set()
    until(lambda: window.voice_input.worker_closed, window, app)
    assert window.voice_input.halted and window._halted
    assert script.cleanup_failed
    assert all(registry in window.voice_input.retained_owners for registry in script.cleanup_failed)
    assert window._history == []


def test_explicit_future_cancel_cannot_hide_provider_cleanup_failure(chat, app):
    script = Script(cleanup_failure=True)
    script.cleanup_release = Event()
    window, _, captures, _ = chat(script)
    start(window)
    submit_capture(window, captures)
    until(script.cleanup_started.is_set, window, app)
    future = window.voice_input._job['future']
    assert future.cancel()
    assert future.cancelled() and window.voice_input.service.active
    script.cleanup_release.set()
    until(lambda: window.voice_input.halted, window, app)
    assert window._halted and script.cleanup_failed
    assert all(registry in window.voice_input.retained_owners for registry in script.cleanup_failed)
    assert window._history == []


@pytest.mark.parametrize('field', ['command_id', 'generation'])
def test_stale_transcript_identity_cannot_create_user_chat(chat, app, field):
    window, script, captures, _ = chat()
    async def wrong_result(command):
        result = TranscriptResult(command.command_id, command.generation,
            text='Stale voice text.', state='completed')
        return replace(result, **{field: result.command_id + '-old' if field == 'command_id' else result.generation + 1})
    window.voice_input.service.handle = wrong_result
    start(window)
    submit_capture(window, captures)
    until(lambda: window.voice_input.settled, window, app)
    assert window._history == [] and window.active_turn is None
    assert script.registries == []


def test_stalled_capture_cleanup_deadline_halts_and_retains_owner(chat):
    window, script, captures, clock = chat()
    start(window)
    capture = submit_capture(window, captures, stopped=False)
    clock.now += window.voice_input.cleanup_timeout
    window.voice_input.tick()
    assert window.voice_input.halted and window._halted
    assert capture in window.voice_input.retained_owners
    assert script.registries == [] and window._history == []


def test_other_chat_activity_discards_late_transcript_and_captures_are_independent(chat, app):
    policy = ProactiveConversation()
    script = Script()
    script.release = Event()
    first, _, first_captures, _ = chat(script, policy=policy)
    second, _, second_captures, _ = chat(policy=policy, shared=first.speech.player)
    start(first)
    submit_capture(first, first_captures)
    until(script.started.is_set, first, app)
    second.input.setPlainText('Other chat draft.')
    second_session = second.automation.session_id
    activity_sequence = policy._sequence
    second_sequence = policy.sessions[second_session].sequence
    assert policy.latest_session == second_session
    first.voice_input.tick()
    script.release.set()
    until(lambda: first.voice_input.settled, first, app)
    assert first._history == [] and first.active_turn is None
    assert second.input.toPlainText() == 'Other chat draft.' and second_captures == []
    assert policy._sequence == activity_sequence and policy.latest_session == second_session
    assert policy.sessions[second_session].sequence == second_sequence
    assert policy.sessions[second_session].user_active
    assert not policy.sessions[first.automation.session_id].user_active
    second.input.clear()
    start(second)
    assert len(first_captures) == len(second_captures) == 1
    assert first_captures[0] is not second_captures[0]


def test_ordinary_chat_turn_rejects_ptt_and_shared_playback_blocks_capture(chat, app):
    window, _, captures, _ = chat()
    window.input.setPlainText('Typed question.')
    assert window.send()
    window.voice_input.checkbox.setChecked(True)
    assert not window.voice_input.start()
    assert captures == []
    until(lambda: window.active_turn is None, window, app)
    player = window.speech.player
    player.play(bytes(3200), 16000, turn_id='other-chat', speech_id='other', segment_id='one')
    worker = player.worker
    assert window.voice_input.start()
    assert captures == []
    assert window.voice_input.busy and not worker.cancelled
    player.cancel('other-chat-stopped')
    window.voice_input.tick()
    assert captures == []
    worker.close()
    until(lambda: captures, window, app)


def test_capture_busy_in_one_chat_blocks_shared_automatic_work(chat, app):
    policy = ProactiveConversation()
    first, _, captures, clock = chat(policy=policy)
    second, second_script, second_captures, second_clock = chat(policy=policy, shared=first.speech.player)
    start(first)
    second.voice_checkbox.setChecked(True)
    second.automation.checkbox.setChecked(True)
    second.automation.available = {'reflection': True, 'llm': True, 'tts': True}
    clock.now = second_clock.now = 60
    first.voice_input.tick()
    first.automation.tick()
    second.automation.tick()
    assert second.automation._job is None and second.active_turn is None
    assert second_script.calls('reflection') == []
    assert captures and second_captures == []
    assert policy.sessions[first.automation.session_id].busy


def test_ptt_interrupts_proactive_speech_but_capture_waits_for_device_cleanup(chat, app):
    window, script, captures, clock = chat(Script(voice=True))
    window.voice_checkbox.setChecked(True)
    window.automation.checkbox.setChecked(True)
    window.automation.available = {'reflection': True, 'llm': True, 'tts': True}
    window.automation.tick()
    clock.now = 30
    policy = window.automation.policy
    attempt = policy.begin(clock())
    assert attempt is not None
    decision = {'action': 'SPEAK', 'topic': 'A new music topic', 'cue': 'Ask about a favorite song.'}
    assert policy.apply_decision(attempt, decision, clock()) == 'SPEAK'
    assert window._start_proactive(attempt, decision)
    until(lambda: window.speech.player.worker is not None, window, app)
    worker = window.speech.player.worker
    assert window._active.command.operation == 'proactive_chat'
    start(window)
    assert worker.cancelled and not worker.stopped and captures == []
    assert window.voice_input.busy and window.voice_input._job['stage'] == 'waiting'
    until(lambda: window._active.future.done(), window, app)
    assert captures == []
    worker.close()
    until(lambda: captures, window, app)
    assert window._history == [] and script.calls('stt') == []


def test_single_shutdown_releases_capture_before_shared_session_unregisters(chat):
    window, _, captures, _ = chat()
    start(window)
    capture = captures[0]
    policy = window.automation.policy
    session_id = window.automation.session_id
    assert policy.input_owner[0] == session_id and session_id in policy.sessions
    def natural_close(timeout=0):
        capture.close_calls.append(timeout)
        if timeout > 0:
            capture.stopped = True
            capture.result = (False, 'capture_cancelled')
        return capture.stopped
    capture.close = natural_close
    # No GUI polling after shutdown may be needed to release the shared session.
    assert window.shutdown()
    assert any(timeout > 0 for timeout in capture.close_calls)
    assert window.voice_input.settled and policy.input_owner is None
    assert session_id not in policy.sessions and not window.automation._registered
