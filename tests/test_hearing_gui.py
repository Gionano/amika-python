"""Native hands-free supervision with synthetic observed PCM and capture owners."""

from array import array
from collections import deque
import os
from threading import Event
import time

import pytest
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from amika.audio.wasapi_player import WasapiPcmPlayer
from amika.audio.listening_worker import CaptureFrame
from amika.conversation.proactive import ProactiveConversation
from amika.core.paths import AppPaths
from amika.ui.avatar_playback import AvatarPlaybackRelay
from amika.ui.chat_window import ChatWindow
from test_avatar_playback_relay import Proxy, Worker
from test_voice_input_gui import Capture, Clock, Script


os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')


class Listening:
    def __init__(self, *, session_id, generation, seconds):
        assert seconds == 30
        self.session_id, self.generation = session_id, generation
        self.frames = deque()
        self.result = None
        self.stopped = False
        self.finishes = self.cancels = 0
        self.close_calls = []
        self.sequence, self.offset, self.now = 0, 0, -32

    def drain(self):
        frames = tuple(self.frames)
        self.frames.clear()
        return frames

    def finish(self):
        self.finishes += 1
        return True

    def cancel(self):
        self.cancels += 1

    def close(self, timeout=0):
        self.close_calls.append(timeout)
        return self.stopped


@pytest.fixture(scope='module')
def app():
    return QApplication.instance() or QApplication(['hearing-tests'])


def until(predicate, window, app, timeout=3):
    deadline = time.monotonic() + timeout
    while True:
        window._poll()
        app.processEvents()
        if predicate():
            return
        if time.monotonic() >= deadline:
            raise AssertionError('Native hands-free fixture did not settle.')
        QTest.qWait(3)


@pytest.fixture
def chat(tmp_path, app):
    owners = []
    def create(script=None, *, policy=None, shared=None):
        script, clock = script or Script(), Clock()
        listening, captures = [], []
        def listening_factory(**kwargs):
            worker = Listening(**kwargs)
            worker.now = clock.now * 1000 - 32
            listening.append(worker)
            return worker
        def capture_factory(seconds, *, push_to_talk):
            capture = Capture(seconds, push_to_talk=push_to_talk)
            captures.append(capture)
            return capture
        player = shared if shared is not None else WasapiPcmPlayer(worker_factory=Worker)
        relay = AvatarPlaybackRelay(player, Proxy())
        window = ChatWindow(AppPaths(tmp_path), registry_factory=script.factory,
            player=player, relay=relay, listening_factory=listening_factory,
            capture_factory=capture_factory, conversation_policy=policy, automation_clock=clock)
        owners.append((window, script, listening, captures, player, relay))
        return window, script, clock, listening, captures
    yield create
    for window, script, listening, captures, player, relay in owners:
        if script.release is not None:
            script.release.set()
        if script.cleanup_release is not None:
            script.cleanup_release.set()
        for owner in listening:
            if owner.result is None:
                owner.result = (False, 'capture_cancelled')
            owner.stopped = True
        for owner in captures:
            if owner.result is None:
                owner.result = (False, 'capture_cancelled')
            owner.stopped = True
        clean = window.shutdown()
        assert clean or window._halted or window.hearing.halted or window.voice_input.halted
        assert not window._worker._thread.is_alive()
        assert not window.automation.worker._thread.is_alive()
        relay.close()
        assert player.close()
        window.deleteLater()
        relay.deleteLater()
        player.deleteLater()
    app.processEvents()


def arm(window):
    window.voice_input.checkbox.setChecked(True)
    window.hearing.checkbox.setChecked(True)
    window.hearing.tick()


def enqueue(worker, clock, level=.1, *, echo=True, changes=None):
    worker.sequence += 1
    worker.now += 32
    pcm = array('h', [round(level * 32768)] * 512).tobytes()
    value = CaptureFrame(worker.session_id, worker.generation, worker.sequence,
        worker.offset, pcm, worker.now, echo)
    worker.offset += 512
    if changes:
        for key, item in changes.items():
            object.__setattr__(value, key, item)  # Malformed native-boundary fixture.
    worker.frames.append(value)
    clock.now = max(clock.now, worker.now / 1000)
    return value


def feed(window, worker, clock, count, level=.1, *, echo=True):
    for _ in range(count):
        enqueue(worker, clock, level, echo=echo)
        window.hearing.tick()


def segment(window, worker, clock):
    feed(window, worker, clock, 13, .1)
    feed(window, worker, clock, 30, 0)


def finish_capture(window, worker, *, stopped=True, result=(True, 'capture_complete')):
    worker.result, worker.stopped = result, stopped
    window.hearing.tick()


def test_opening_defaults_to_no_microphone_no_hands_free_and_no_worker(chat):
    window, script, _, listening, captures = chat()
    assert not window.hearing.checkbox.isChecked()
    assert not window.voice_input.checkbox.isChecked()
    assert window.hearing.settled and not window.hearing.busy and not window.hearing.listening
    assert listening == captures == script.registries == []


def test_hands_free_requires_separate_microphone_opt_in(chat):
    window, script, _, listening, _ = chat()
    window.hearing.checkbox.setChecked(True)
    window.hearing.tick()
    assert listening == [] and script.registries == []
    window.voice_input.checkbox.setChecked(True)
    window.hearing.tick()
    assert len(listening) == 1 and window.hearing.listening
    assert script.registries == [] and not window.hearing.busy


def test_idle_capture_does_not_block_automatic_conversation(chat):
    window, script, clock, listening, _ = chat()
    arm(window)
    worker = listening[0]
    feed(window, worker, clock, 10, 0)
    window.automation.tick()
    assert window.hearing.listening and not window.hearing.busy
    assert not window.automation.policy.sessions[window.automation.session_id].busy
    assert script.calls('stt') == []


def test_silent_epoch_restarts_without_transcription_after_cleanup(chat):
    window, script, clock, listening, _ = chat()
    arm(window)
    first = listening[0]
    feed(window, first, clock, 4, 0)
    finish_capture(window, first)
    window.hearing.tick()
    assert len(listening) == 2 and listening[1].generation > first.generation
    assert first.close_calls and not window.hearing.busy
    assert script.registries == []


def test_detected_voice_then_silence_waits_for_capture_cleanup_before_stt(chat, app):
    window, script, clock, listening, _ = chat()
    arm(window)
    worker = listening[0]
    segment(window, worker, clock)
    assert worker.finishes == 1 and window.hearing.busy
    assert script.registries == []
    finish_capture(window, worker, stopped=False)
    assert script.registries == [] and window.hearing.busy
    worker.stopped = True
    until(lambda: script.calls('stt'), window, app)
    until(lambda: window.active_turn is None and window.voice_input.settled and len(window._history) == 2,
        window, app)
    assert window._history[0]['content'] == 'Spoken question.'
    assert worker.close_calls and window._history[1]['content'] == 'Typed answer.'


def test_silence_must_exceed_900_ms_before_segment_finishes(chat):
    window, script, clock, listening, _ = chat()
    arm(window)
    worker = listening[0]
    feed(window, worker, clock, 13, .1)
    feed(window, worker, clock, 29, 0)
    assert worker.finishes == 0 and window.hearing.busy
    feed(window, worker, clock, 1, 0)
    assert worker.finishes == 1 and script.registries == []


def test_capture_epoch_ends_short_voice_without_inventing_pcm(chat):
    window, script, clock, listening, _ = chat()
    arm(window)
    worker = listening[0]
    feed(window, worker, clock, 4, .1)
    finish_capture(window, worker)
    window.hearing.tick()
    assert script.registries == [] and not window.hearing.busy
    assert len(listening) == 2


def test_clean_native_epoch_finalizes_partial_voice_using_only_captured_pcm(chat, app):
    window, script, clock, listening, _ = chat()
    arm(window)
    worker = listening[0]
    frames = []
    for _ in range(13):
        frames.append(enqueue(worker, clock))
        window.hearing.tick()
    finish_capture(window, worker)
    until(lambda: script.calls('stt'), window, app)
    import wave
    from io import BytesIO
    with wave.open(BytesIO(script.calls('stt')[0]['request']['audio']), 'rb') as wav:
        assert wav.readframes(wav.getnframes()) == b''.join(frame.pcm for frame in frames)


@pytest.mark.parametrize('action', ['typing', 'clear', 'mic_off', 'hands_free_off', 'close'])
def test_user_activity_discards_owned_voice_and_late_old_frames(chat, app, action):
    window, script, clock, listening, _ = chat()
    arm(window)
    worker = listening[0]
    feed(window, worker, clock, 13)
    if action == 'typing':
        window.input.setPlainText('Preserved typed draft.')
    elif action == 'clear':
        window.clear_chat()
    elif action == 'mic_off':
        window.voice_input.checkbox.setChecked(False)
    elif action == 'hands_free_off':
        window.hearing.checkbox.setChecked(False)
    else:
        window.close()
    window.hearing.tick()
    assert worker.cancels
    segment(window, worker, clock)  # These cancelled capture frames cannot revive speech.
    finish_capture(window, worker)
    assert script.calls('stt') == [] and window._history == []
    if action == 'typing':
        assert window.input.toPlainText() == 'Preserved typed draft.'


def test_ptt_pauses_hands_free_and_waits_for_its_native_owner(chat, app):
    window, script, _, listening, captures = chat()
    arm(window)
    worker = listening[0]
    assert window.voice_input.start()
    assert worker.cancels and captures == []
    window.voice_input.tick()
    assert captures == [] and not worker.stopped
    finish_capture(window, worker, result=(False, 'capture_cancelled'))
    until(lambda: captures, window, app)
    assert len(captures) == 1 and script.calls('stt') == []


@pytest.mark.parametrize('changes', [{'session_id': 'other'}, {'generation': 99},
    {'sequence': 3}, {'offset': 512}, {'nowms': -1}, {'echo_cancelled': 1}])
def test_unowned_or_malformed_capture_frame_never_reaches_stt(chat, changes):
    window, script, clock, listening, _ = chat()
    arm(window)
    worker = listening[0]
    enqueue(worker, clock, changes=changes)
    window.hearing.tick()
    assert not window.hearing.busy and script.registries == []


def test_capture_gap_fences_preceding_voice_samples(chat):
    window, script, clock, listening, _ = chat()
    arm(window)
    worker = listening[0]
    feed(window, worker, clock, 13)
    worker.now += 101
    enqueue(worker, clock)
    window.hearing.tick()
    finish_capture(window, worker)
    assert script.calls('stt') == [] and window._history == []


def test_capture_cleanup_failure_halts_and_retains_native_owner(chat):
    window, script, clock, listening, _ = chat()
    arm(window)
    worker = listening[0]
    segment(window, worker, clock)
    finish_capture(window, worker, stopped=False, result=(False, 'capture_cleanup_failed'))
    assert window.hearing.halted and window._halted
    assert worker in window.hearing.retained_owners and not window.hearing.settled
    assert script.registries == []


def test_other_chat_voice_activity_blocks_shared_automatic_work(chat):
    policy = ProactiveConversation()
    first, _, clock, listening, _ = chat(policy=policy)
    second, script, second_clock, _, _ = chat(policy=policy, shared=first.speech.player)
    arm(first)
    feed(first, listening[0], clock, 13)
    second.voice_checkbox.setChecked(True)
    second.automation.checkbox.setChecked(True)
    second.automation.available = {'reflection': True, 'llm': True, 'tts': True}
    second_clock.now = clock.now = 60
    first.automation.tick()
    second.automation.tick()
    assert first.hearing.busy and policy.sessions[first.automation.session_id].busy
    assert second.automation._job is None and second.active_turn is None
    assert script.calls('reflection') == []


def test_typing_during_hands_free_stt_discards_late_transcript(chat, app):
    script = Script()
    script.release = Event()
    window, _, clock, listening, _ = chat(script)
    arm(window)
    segment(window, listening[0], clock)
    finish_capture(window, listening[0])
    until(script.started.is_set, window, app)
    window.input.setPlainText('Keep my draft.')
    script.release.set()
    until(lambda: window.voice_input.settled, window, app)
    assert window._history == [] and window.input.toPlainText() == 'Keep my draft.'


def proactive(window, clock, listening, app):
    arm(window)
    window.voice_checkbox.setChecked(True)
    window.automation.checkbox.setChecked(True)
    window.automation.available = {'reflection': True, 'llm': True, 'tts': True}
    window.automation.tick()
    clock.now = 30
    finish_capture(window, listening[0])
    policy = window.automation.policy
    attempt = policy.begin(clock())
    assert attempt is not None
    decision = {'action': 'SPEAK', 'topic': 'A fresh music question', 'cue': 'Ask about a favorite song.'}
    assert policy.apply_decision(attempt, decision, clock()) == 'SPEAK'
    assert window._start_proactive(attempt, decision)
    until(lambda: window.speech.player.worker is not None, window, app)
    if listening[-1].cancels:
        finish_capture(window, listening[-1], result=(False, 'capture_cancelled'))
    assert window.hearing.listening and window.hearing.worker is listening[-1]
    return listening[-1], window.speech.player.worker


@pytest.mark.parametrize('level, echo, count', [(.1, False, 8), (.07, True, 8), (.1, True, 7)])
def test_proactive_voice_interruption_requires_verified_echo_and_sustained_level(chat, app, level, echo, count):
    window, script, clock, listening, _ = chat(Script(voice=True))
    capture, playback = proactive(window, clock, listening, app)
    feed(window, capture, clock, count, level, echo=echo)
    assert not playback.cancelled and window._active.command.operation == 'proactive_chat'
    assert not window.hearing.busy and script.calls('stt') == []


def test_sustained_echo_cancelled_voice_interrupts_proactive_but_stt_waits_both_owners(chat, app):
    window, script, clock, listening, _ = chat(Script(voice=True))
    capture, playback = proactive(window, clock, listening, app)
    feed(window, capture, clock, 7, .1)
    assert not playback.cancelled
    feed(window, capture, clock, 1, .1)
    assert playback.cancelled and window.hearing.busy
    feed(window, capture, clock, 13, .1)
    feed(window, capture, clock, 30, 0)
    assert capture.finishes == 1
    finish_capture(window, capture)
    assert script.calls('stt') == [] and not playback.stopped
    playback.close()
    until(lambda: script.calls('stt'), window, app)
    assert window._history == []


def test_ordinary_typed_turn_cancels_idle_listener_and_fences_late_voice(chat, app):
    window, script, clock, listening, _ = chat()
    arm(window)
    capture = listening[0]
    window.input.setPlainText('Typed work takes ownership.')
    assert window.send()
    assert capture.cancels
    segment(window, capture, clock)
    finish_capture(window, capture)
    until(lambda: window.active_turn is None, window, app)
    assert script.calls('stt') == []
    assert window._history[0]['content'] == 'Typed work takes ownership.'


def test_stale_observed_frame_cancels_voice_without_reusing_earlier_pcm(chat):
    window, script, clock, listening, _ = chat()
    arm(window)
    capture = listening[0]
    feed(window, capture, clock, 13)
    enqueue(capture, clock)
    clock.now += .101
    window.hearing.tick()
    assert capture.cancels
    finish_capture(window, capture)
    assert script.calls('stt') == [] and window._history == []


def test_single_shutdown_releases_native_listening_and_shared_session(chat):
    window, _, clock, listening, _ = chat()
    arm(window)
    capture = listening[0]
    feed(window, capture, clock, 13)
    policy, session_id = window.automation.policy, window.automation.session_id
    assert policy.listening_owner is not None and policy.input_owner is not None
    def natural_close(timeout=0):
        capture.close_calls.append(timeout)
        if timeout > 0:
            capture.result = (False, 'capture_cancelled')
            capture.stopped = True
        return capture.stopped
    capture.close = natural_close
    assert window.shutdown()
    assert window.hearing.settled and policy.listening_owner is None and policy.input_owner is None
    assert session_id not in policy.sessions and not window.automation._registered


@pytest.mark.parametrize('action', ['close', 'microphone_off'])
def test_selected_listener_falls_back_to_surviving_enabled_chat_after_cleanup(chat, app, action):
    policy = ProactiveConversation()
    first, _, _, first_listening, _ = chat(policy=policy)
    second, _, _, second_listening, _ = chat(policy=policy, shared=first.speech.player)
    arm(first)
    arm(second)
    first.hearing.tick()
    assert first_listening[0].cancels and not second_listening
    finish_capture(first, first_listening[0], result=(False, 'capture_cancelled'))
    second.hearing.tick()
    assert second.hearing.listening and policy.listening_selection == second.automation.session_id
    if action == 'close':
        second.close()
        assert second.automation.session_id not in policy.listening_clients
    else:
        second.voice_input.checkbox.setChecked(False)
        assert policy.listening_clients[second.automation.session_id] is False
    assert policy.listening_selection == first.automation.session_id
    first.hearing.tick()
    assert len(first_listening) == 1  # The selected second capture still owns native cleanup.
    finish_capture(second, second_listening[0], result=(False, 'capture_cancelled'))
    if action == 'close':
        until(lambda: not second.automation._registered, second, app)
    first.hearing.tick()
    assert len(first_listening) == 2 and first.hearing.listening
    assert policy.listening_clients[first.automation.session_id] is True


def test_closing_old_selected_chat_preserves_a_newer_listening_selection(chat, app):
    policy = ProactiveConversation()
    first, _, _, first_listening, _ = chat(policy=policy)
    second, _, _, second_listening, _ = chat(policy=policy, shared=first.speech.player)
    third, _, _, third_listening, _ = chat(policy=policy, shared=first.speech.player)
    arm(first)
    arm(second)
    first.hearing.tick()
    finish_capture(first, first_listening[0], result=(False, 'capture_cancelled'))
    second.hearing.tick()
    assert second.hearing.listening
    arm(third)
    assert policy.listening_selection == third.automation.session_id and not third_listening
    second.close()
    assert policy.listening_selection == third.automation.session_id
    assert second.automation.session_id not in policy.listening_clients
    finish_capture(second, second_listening[0], result=(False, 'capture_cancelled'))
    until(lambda: not second.automation._registered, second, app)
    third.hearing.tick()
    assert third.hearing.listening and len(third_listening) == 1
    first.hearing.tick()
    assert len(first_listening) == 1 and policy.listening_selection == third.automation.session_id


def test_other_chat_listener_cannot_interrupt_shared_proactive_audio_or_admit_during_provider_cleanup(chat, app):
    policy = ProactiveConversation()
    first, first_script, first_clock, first_listening, _ = chat(policy=policy)
    second_script = Script(voice=True)
    second_script.cleanup_release = Event()
    second, _, second_clock, _, _ = chat(second_script, policy=policy, shared=first.speech.player)
    arm(first)
    capture = first_listening[0]
    second.voice_checkbox.setChecked(True)
    second.automation.checkbox.setChecked(True)
    second.automation.available = {'reflection': True, 'llm': True, 'tts': True}
    second.automation.tick()
    first_clock.now = second_clock.now = 30
    attempt = policy.begin(second_clock())
    assert attempt is not None and attempt.session_id == second.automation.session_id
    decision = {'action': 'SPEAK', 'topic': 'A second-chat song question', 'cue': 'Ask about a song.'}
    assert policy.apply_decision(attempt, decision, second_clock()) == 'SPEAK'
    assert second._start_proactive(attempt, decision)
    until(lambda: second.speech.player.worker is not None, second, app)
    playback, token = second.speech.player.worker, second.speech.token
    capture.now = first_clock.now * 1000 - 32
    feed(first, capture, first_clock, 8, .1)
    second._poll()
    assert capture.cancels and not first.hearing.busy and not first.voice_input.busy
    assert not playback.cancelled and second.speech.player.clock.current(token)
    assert policy.current(attempt) and first_script.calls('stt') == []
    playback.consumed(len(playback.pcm) // 2, final=True)
    second.speech.player._poll()
    until(second_script.cleanup_started.is_set, second, app)
    assert second.speech.settled and playback.stopped and not second._active.future.done()
    assert policy.sessions[second.automation.session_id].busy
    finish_capture(first, capture)
    first.voice_input.tick()
    first.hearing.tick()
    assert first_script.calls('stt') == [] and not first.voice_input.busy and len(first_listening) == 1
    second_script.cleanup_release.set()
    until(lambda: second.active_turn is None, second, app)
    assert all(registry.closed for registry in second_script.registries)
    first_clock.now = second_clock.now = 30.5
    first.hearing.tick()
    assert first.hearing.listening and len(first_listening) == 2
    segment(first, first_listening[-1], first_clock)
    finish_capture(first, first_listening[-1])
    until(lambda: first_script.calls('stt'), first, app)
    assert all(registry.closed for registry in second_script.registries)
