"""Native private guidance/proactive turns with real Qt and fixture playback."""

import asyncio
from collections import deque
from copy import deepcopy
from dataclasses import replace
import json
import os
from threading import Event, get_ident
import time

import pytest
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from amika.audio.wasapi_player import WasapiPcmPlayer
from amika.audio.wasapi_worker import PlaybackOutcome
from amika.conversation.proactive import ProactiveConversation
from amika.core.paths import AppPaths
from amika.providers import ProviderError
from amika.ui.avatar_playback import AvatarPlaybackRelay
from amika.ui.chat_window import ChatWindow
from test_avatar_playback_relay import Proxy, Worker
from test_coordinator import deep, surface
from test_voice_chat_gui import audio


os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')


class Clock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


class Script:
    def __init__(self, decisions=(), replies=(), *, missing=(), cleanup_failure=False):
        self.decisions = deque(decisions)
        self.replies = deque(replies)
        self.surface_replies = deque()
        self.missing = set(missing)
        self.cleanup_failure = cleanup_failure
        self.requests = []
        self.registries = []
        self.stream_closes = []
        self.tts_mode = 'wav'
        self.reflection_hold = None
        self.reflection_started = Event()
        self.cleanup_hold = None
        self.cleanup_started = Event()
        self.cleanup_failures = []

    def factory(self):
        script = self
        class Registry:
            closed = False

            def get(self, role):
                if role in script.missing:
                    return None
                class Provider:
                    async def stream(self, request):
                        script.requests.append({'role': role, 'thread': get_ident(),
                            'messages': deepcopy(request.get('messages', [])),
                            'text': request.get('text'), 'cancel_event': request.get('cancel_event')})
                        try:
                            if role == 'tts':
                                if script.tts_mode == 'failure':
                                    raise ProviderError('SERVER')
                                yield {'type': 'audio', 'format': 'wav',
                                    'data': audio() if script.tts_mode == 'wav' else b'not a WAV'}
                                return
                            if role == 'reflection':
                                script.reflection_started.set()
                                if script.reflection_hold is not None:
                                    while not script.reflection_hold.is_set() and not request['cancel_event'].is_set():
                                        await asyncio.sleep(.005)
                                value = script.decisions.popleft() if script.decisions else {'action': 'SKIP'}
                                payload = json.dumps(value)
                            elif role == 'surface':
                                payload = script.surface_replies.popleft() if script.surface_replies else surface('think', '')
                            else:
                                payload = script.replies.popleft() if script.replies else deep('A new angle is worth considering.')
                            yield {'type': 'text', 'delta': payload}
                            yield {'type': 'done'}
                        finally:
                            script.stream_closes.append(role)
                return Provider()

            def reply_options(self):
                return {'tts_available': 'tts' not in script.missing, 'tts_params': {}}

            def status(self, role):
                return {'code': 'UNCONFIGURED'}

            async def aclose(self):
                script.cleanup_started.set()
                if script.cleanup_hold is not None:
                    while not script.cleanup_hold.is_set():
                        try:
                            await asyncio.sleep(.005)
                        except asyncio.CancelledError:
                            # A controlled provider finishes its owned teardown
                            # even after its public command future is cancelled.
                            continue
                self.closed = True
                if script.cleanup_failure:
                    script.cleanup_failures.append(self)
                    raise RuntimeError('private-provider-secret')
        registry = Registry()
        script.registries.append(registry)
        return registry

    def calls(self, role):
        return [value for value in self.requests if value['role'] == role]


@pytest.fixture(scope='module')
def app():
    return QApplication.instance() or QApplication(['conversation-automation-tests'])


def until(predicate, window, app, timeout=3):
    deadline = time.monotonic() + timeout
    while True:
        window._poll()
        app.processEvents()
        if predicate():
            return
        if time.monotonic() >= deadline:
            raise AssertionError('Native conversation automation did not settle.')
        QTest.qWait(3)


@pytest.fixture
def chat(tmp_path, app):
    owners = []
    def create(script=None, policy=None):
        script, clock = script or Script(), Clock()
        workers = []
        def worker_factory(*args):
            worker = Worker(*args)
            workers.append(worker)
            return worker
        player = WasapiPcmPlayer(worker_factory=worker_factory)
        relay = AvatarPlaybackRelay(player, Proxy())
        window = ChatWindow(AppPaths(tmp_path), registry_factory=script.factory,
            player=player, relay=relay, conversation_policy=policy, automation_clock=clock)
        owners.append((window, player, relay))
        return window, script, clock, workers
    yield create
    for window, player, relay in owners:
        cleaned = window.shutdown()
        assert cleaned or window._halted or window.automation.halted
        assert not window._worker._thread.is_alive()
        assert not window.automation.worker._thread.is_alive()
        relay.close()
        assert player.close()
        window.deleteLater()
        relay.deleteLater()
        player.deleteLater()
    app.processEvents()


def arm(window, app):
    window.voice_checkbox.setChecked(True)
    window.automation.checkbox.setChecked(True)
    until(lambda: all(window.automation.available.values()) and window.automation._job is None, window, app)


def send(window, text='A real user question.'):
    window.input.setPlainText(text)
    assert window.send()


def finish_voice_turn(window, app):
    def done():
        worker = window.speech.player.worker
        if worker is not None:
            worker.consumed(len(worker.pcm) // 2, final=True)
            window.speech.player._poll()
        return window.active_turn is None
    until(done, window, app)


def status(window, clock):
    return window.automation.policy.status(window.automation.session_id, clock())


def test_opening_and_voice_alone_never_discover_or_initiate_automatic_work(chat, app):
    window, script, clock, workers = chat()
    assert not window.automation.checkbox.isChecked() and not window.voice_checkbox.isChecked()
    clock.advance(300)
    window._poll()
    assert script.registries == [] and script.requests == [] and workers == []
    window.voice_checkbox.setChecked(True)
    window._poll()
    app.processEvents()
    assert script.registries == [] and status(window, clock)['status'] == 'disabled'
    assert window._worker._handler.__self__ is window._service
    assert window.automation.worker._handler.__self__ is window.automation.service
    assert not isinstance(window.automation.service, ChatWindow)


def test_explicit_voice_readiness_needs_no_microphone_or_user_message_and_keeps_30_seconds(chat, app):
    window, script, clock, workers = chat(Script([{'action': 'GUIDE', 'hint': 'Allow the listener room.'}]))
    window.automation.checkbox.setChecked(True)
    clock.advance(100)
    window._poll()
    assert script.registries == [] and status(window, clock)['reason'] == 'audio_not_ready'
    arm(window, app)
    assert script.calls('reflection') == [] and script.calls('llm') == [] and workers == []
    clock.advance(29.999)
    window._poll()
    assert script.calls('reflection') == []
    clock.advance(.001)
    until(lambda: window.automation.guidance()['hint'] == 'Allow the listener room.', window, app)
    assert len(script.calls('reflection')) == 1 and script.calls('llm') == [] and workers == []
    assert window._history == []


def test_requested_reflection_waits_for_final_pause_drain_and_stopped_owner(chat, app):
    script = Script([{'action': 'GUIDE', 'hint': 'PRIVATE_DIRECTION', 'plan': ['Leave useful space.']}],
        [deep('A useful completed answer.', reflectionRequest='Finish the practical point.')])
    window, script, clock, workers = chat(script)
    arm(window, app)
    send(window)
    until(lambda: workers and any(value['type'] == 'conversation_done' for value in window._active.metadata), window, app)
    clock.advance(90)
    window._poll()
    assert script.calls('reflection') == [] and window._history == []
    worker = workers[0]
    total = len(worker.pcm) // 2
    worker.consumed(total - 1)
    window.speech.player._poll()
    window._poll()
    assert script.calls('reflection') == []
    worker.consumed(total)
    worker.latest = replace(worker.latest, drained=True)
    window.speech.player._poll()
    window._poll()
    assert script.calls('reflection') == [] and window.active_turn is not None
    worker.consumed(total, final=True)
    window.speech.player._poll()
    until(lambda: window.automation.guidance()['hint'] == 'PRIVATE_DIRECTION', window, app)
    payload = json.loads(script.calls('reflection')[0]['messages'][-1]['content'])
    assert payload['trigger'] == 'reflection' and payload['request'] == 'Finish the practical point.'
    assert payload['visionContext'] == ''
    assert window.active_turn is None and len(workers) == 1
    assert [value['role'] for value in window._history] == ['user', 'assistant']
    assert 'PRIVATE_DIRECTION' not in str(window._history)
    assert all(value['thread'] != get_ident() for value in script.requests)


def test_guide_hint_is_consumed_by_next_deep_reply_and_plan_stays_private(chat, app):
    script = Script([{'action': 'GUIDE', 'hint': 'PRIVATE_HINT', 'plan': ['PRIVATE_PLAN']}])
    window, script, clock, _ = chat(script)
    arm(window, app)
    clock.advance(30)
    until(lambda: window.automation.guidance()['hint'] == 'PRIVATE_HINT', window, app)
    script.surface_replies.append(surface('say', 'A simple greeting.'))
    send(window, 'Hello.')
    finish_voice_turn(window, app)
    assert window.automation.guidance()['hint'] == 'PRIVATE_HINT' and script.calls('llm') == []
    script.surface_replies.append(surface('think', ''))
    script.replies.append(deep('A considered answer.'))
    send(window, 'A substantive question.')
    finish_voice_turn(window, app)
    assert len(script.calls('llm')) == 1
    system = script.calls('llm')[0]['messages'][0]['content']
    assert 'PRIVATE_HINT' in system and 'PRIVATE_PLAN' in system
    assert window.automation.guidance() == {'hint': '', 'plan': ('PRIVATE_PLAN',)}
    assert 'PRIVATE_' not in str(window._history)


def test_speak_starts_a_fresh_assistant_only_turn_without_cue_or_fake_user_history(chat, app):
    script = Script([{'action': 'SPEAK', 'topic': 'Fresh musical preference', 'cue': 'PRIVATE_CUE: ask about a new favorite song.'}],
        [deep('Which song would you choose today?')])
    window, script, clock, workers = chat(script)
    arm(window, app)
    clock.advance(30)
    until(lambda: workers and window._active is not None, window, app)
    command = window._active.command
    assert command.operation == 'proactive_chat' and command.payload['messages'] == ()
    assert script.calls('surface') == []
    messages = script.calls('llm')[0]['messages']
    assert [value['role'] for value in messages] == ['system']
    assert 'PRIVATE_CUE' in messages[0]['content']
    assert window._history == [] and len(window._bubbles) == 1
    finish_voice_turn(window, app)
    assert window._history == [{'role': 'assistant', 'content': 'Which song would you choose today?'}]
    assert status(window, clock)['unanswered'] == 1
    send(window, 'A real reply to the question.')
    finish_voice_turn(window, app)
    assert [value['role'] for value in window._history] == ['assistant', 'user', 'assistant']
    assert 'PRIVATE_CUE' not in str(window._history)


def test_two_successfully_played_unsolicited_turns_stop_until_real_user_activity(chat, app):
    script = Script([{'action': 'SPEAK', 'topic': 'Music preference', 'cue': 'Ask about new music.'},
        {'action': 'SPEAK', 'topic': 'Weekend walking place', 'cue': 'Ask about a favorite walking place.'}],
        [deep('Which new song do you enjoy?'), deep('Where would you enjoy a short walk?')])
    window, script, clock, workers = chat(script)
    arm(window, app)
    for count in (1, 2):
        clock.advance(30)
        until(lambda: len(workers) == count and window.active_turn is not None, window, app)
        assert status(window, clock)['unanswered'] == count - 1
        finish_voice_turn(window, app)
        assert status(window, clock)['unanswered'] == count
    clock.advance(300)
    window._poll()
    assert len(script.calls('reflection')) == 2 and len(workers) == 2
    assert status(window, clock)['reason'] == 'unanswered_limit'
    window.input.setPlainText('My actual reply')
    assert status(window, clock)['unanswered'] == 0
    assert status(window, clock)['reason'] == 'user_input'


@pytest.mark.parametrize('failure', ['no_audio', 'tts_failure', 'device_failure'])
def test_failed_unsolicited_audio_never_counts_or_restarts_a_loop(chat, app, failure):
    script = Script([{'action': 'SPEAK', 'topic': 'A fresh idea', 'cue': 'Offer a fresh practical idea.'}])
    if failure != 'device_failure':
        script.tts_mode = 'invalid' if failure == 'no_audio' else 'failure'
    window, script, clock, workers = chat(script)
    arm(window, app)
    clock.advance(30)
    until(lambda: bool(script.calls('llm')), window, app)
    if failure == 'device_failure':
        until(lambda: bool(workers), window, app)
        workers[0].result = PlaybackOutcome(False, 'device_failed')
        workers[0].stopped = True
        window.speech.player._poll()
    until(lambda: window.active_turn is None, window, app)
    assert status(window, clock)['unanswered'] == 0 and status(window, clock)['status'] == 'failed'
    clock.advance(300)
    window._poll()
    assert len(script.calls('reflection')) == 1
    assert window.send_button.isEnabled()


def test_typing_cancels_a_private_decision_and_late_output_is_not_spoken(chat, app):
    script = Script([{'action': 'SPEAK', 'topic': 'Obsolete topic', 'cue': 'Obsolete cue.'}])
    script.reflection_hold = Event()
    window, script, clock, workers = chat(script)
    arm(window, app)
    clock.advance(30)
    until(script.reflection_started.is_set, window, app)
    attempt = window.automation.policy.active_attempt
    window.input.setPlainText('The actual next message.')
    script.reflection_hold.set()
    until(lambda: window.automation._job is None, window, app)
    assert not window.automation.policy.current(attempt)
    assert workers == [] and script.calls('llm') == [] and window._history == []
    assert window.input.toPlainText() == 'The actual next message.'
    assert window.send()
    finish_voice_turn(window, app)
    assert window._history[0]['content'] == 'The actual next message.'


def test_typing_cancels_owned_proactive_audio_and_keeps_draft_until_native_cleanup(chat, app):
    window, script, clock, workers = chat(Script([
        {'action': 'SPEAK', 'topic': 'Unfinished thought', 'cue': 'Continue one useful thought.'}]))
    arm(window, app)
    clock.advance(30)
    until(lambda: bool(workers), window, app)
    old_turn = window._active
    window.input.setPlainText('A real interruption')
    until(lambda: old_turn.future.done(), window, app)
    assert workers[0].cancelled and window.active_turn is not None
    assert window._history == [] and status(window, clock)['unanswered'] == 0
    workers[0].consumed(len(workers[0].pcm) // 2, final=True)
    until(lambda: window.active_turn is None, window, app)
    assert window.input.toPlainText() == 'A real interruption' and window._history == []
    clock.advance(300)
    window._poll()
    assert len(script.calls('reflection')) == 1


@pytest.mark.parametrize('slot', ['reflection', 'llm', 'tts'])
def test_unavailable_required_slot_blocks_decisions_and_physical_work(chat, app, slot):
    window, script, clock, workers = chat(Script(missing=[slot]))
    window.voice_checkbox.setChecked(True)
    window.automation.checkbox.setChecked(True)
    until(lambda: bool(script.registries) and window.automation._job is None, window, app)
    clock.advance(300)
    window._poll()
    assert script.calls('reflection') == [] and workers == []
    assert status(window, clock)['reason'] == 'unavailable_' + slot
    assert window.send_button.isEnabled()


def test_failed_discovery_cleanup_retains_owner_and_halts_new_work(chat, app):
    window, script, _, workers = chat(Script(cleanup_failure=True))
    window.voice_checkbox.setChecked(True)
    window.automation.checkbox.setChecked(True)
    until(lambda: window.automation.halted, window, app)
    assert window._halted and window.automation.retained_owners == script.registries
    assert script.calls('reflection') == [] and workers == []
    window.input.setPlainText('Cannot bypass cleanup')
    assert not window.send()


def test_close_cancels_private_work_and_joins_both_owned_workers(chat, app):
    script = Script([{'action': 'GUIDE', 'hint': 'A late hint.'}])
    script.reflection_hold = Event()
    window, script, clock, workers = chat(script)
    arm(window, app)
    clock.advance(30)
    until(script.reflection_started.is_set, window, app)
    window.close()
    script.reflection_hold.set()
    until(lambda: window._worker_closed and window.automation.worker_closed, window, app)
    assert window.active_turn is None and window.automation.policy.sessions == {}
    assert workers == [] and all(registry.closed for registry in script.registries)


def test_shared_policy_latest_ready_session_and_other_busy_chat_fence_automatic_work(chat, app):
    policy = ProactiveConversation()
    first, first_script, first_clock, first_workers = chat(policy=policy)
    second, second_script, second_clock, second_workers = chat(policy=policy)
    arm(first, app)
    arm(second, app)
    second.input.setPlainText('Active typing in latest chat')
    first_clock.advance(30)
    second_clock.advance(30)
    first._poll()
    second._poll()
    assert first_script.calls('reflection') == second_script.calls('reflection') == []
    assert first_workers == second_workers == []
    assert status(first, first_clock)['reason'] == 'another_conversation'
    assert status(second, second_clock)['reason'] == 'user_input'


@pytest.mark.parametrize('action', ['uncheck', 'close'])
def test_one_window_disabling_or_closing_preserves_other_explicit_automatic_selection(chat, app, action):
    policy = ProactiveConversation()
    first, first_script, _, first_workers = chat(policy=policy)
    second, second_script, second_clock, second_workers = chat(
        Script([{'action': 'GUIDE', 'hint': 'The remaining selected conversation is ready.'}]), policy=policy)
    arm(first, app)
    arm(second, app)
    if action == 'uncheck':
        first.automation.checkbox.setChecked(False)
        first._poll()
    else:
        first.close()
    assert policy.enabled and second.automation.enabled
    second_clock.advance(30)
    until(lambda: second.automation.guidance()['hint'] == 'The remaining selected conversation is ready.', second, app)
    assert len(second_script.calls('reflection')) == 1
    assert first_script.calls('reflection') == [] and first_workers == second_workers == []
    second.automation.checkbox.setChecked(False)
    second._poll()
    assert not policy.enabled


def test_other_window_activity_cancels_proactive_playback_after_decision_job_is_gone(chat, app):
    policy = ProactiveConversation()
    first, first_script, _, first_workers = chat(policy=policy)
    second, second_script, second_clock, second_workers = chat(Script([
        {'action': 'SPEAK', 'topic': 'An unfinished new angle', 'cue': 'Offer one useful new detail.'}]), policy=policy)
    arm(first, app)
    arm(second, app)
    second_clock.advance(30)
    until(lambda: bool(second_workers), second, app)
    old_turn = second._active
    assert old_turn is not None and second.automation._job is None
    first.input.setPlainText('A real message in the other conversation')
    second._poll()
    assert old_turn.mailbox.is_set() and second_workers[0].cancelled
    assert second.active_turn == old_turn.command.command_id and second._history == []
    second_workers[0].consumed(len(second_workers[0].pcm) // 2, final=True)
    until(lambda: second.active_turn is None, second, app)
    assert second._history == [] and status(second, second_clock)['unanswered'] == 0
    assert first.input.toPlainText() == 'A real message in the other conversation'
    second_clock.advance(300)
    second._poll()
    first._poll()
    assert len(second_script.calls('reflection')) == 1
    assert first_script.calls('reflection') == [] and first_workers == []


def test_user_activity_during_ordinary_voice_rejects_stale_requested_reflection_without_wedge(chat, app):
    script = Script([{'action': 'SKIP'}], [
        deep('An already completed answer.', reflectionRequest='This obsolete request must not run.')])
    window, script, clock, workers = chat(script)
    arm(window, app)
    send(window)
    until(lambda: bool(workers) and any(value['type'] == 'conversation_done'
        for value in window._active.metadata), window, app)
    original_sequence = window._active.activity_sequence
    clock.advance(10)
    window.input.setPlainText('New activity while the ordinary answer speaks')
    window.input.clear()
    assert window.automation.policy.sessions[window.automation.session_id].sequence != original_sequence
    assert not workers[0].cancelled
    finish_voice_turn(window, app)
    assert not status(window, clock)['reflectionPending'] and script.calls('reflection') == []
    assert [value['role'] for value in window._history] == ['user', 'assistant']
    clock.advance(30)
    until(lambda: bool(script.calls('reflection')) and window.automation._job is None, window, app)
    payload = json.loads(script.calls('reflection')[0]['messages'][-1]['content'])
    assert payload['trigger'] == 'idle' and payload['request'] == ''
    assert len(script.calls('reflection')) == 1


@pytest.mark.parametrize('operation', ['reflection', 'readiness'])
def test_cleanup_failure_after_close_survives_cancelled_command_future(chat, app, operation):
    script = Script([{'action': 'GUIDE', 'hint': 'A never published private direction.'}])
    script.reflection_hold = Event()
    window, script, clock, workers = chat(script)
    if operation == 'reflection':
        arm(window, app)
        script.cleanup_started.clear()
        clock.advance(30)
        until(script.reflection_started.is_set, window, app)
    else:
        script.cleanup_hold = Event()
        window.voice_checkbox.setChecked(True)
        window.automation.checkbox.setChecked(True)
        until(script.cleanup_started.is_set, window, app)
    script.cleanup_hold = script.cleanup_hold or Event()
    script.cleanup_failure = True
    command_future = window.automation._job['future']
    try:
        window.close()
        window._poll()
        until(script.cleanup_started.is_set, window, app)
        assert command_future.cancelled()
        script.cleanup_hold.set()
        script.reflection_hold.set()
        assert not window.shutdown(timeout=3)
        assert script.cleanup_failures
        assert all(owner in window.automation.retained_owners for owner in script.cleanup_failures)
        assert window.automation.halted and window._halted
        retained_session = window.automation.policy.sessions[window.automation.session_id]
        assert retained_session.busy and not retained_session.audio_ready and workers == []
        assert 'private-provider-secret' not in window.automation.status.text()
        assert not window._worker._thread.is_alive()
        assert not window.automation.worker._thread.is_alive()
    finally:
        script.cleanup_hold.set()
        script.reflection_hold.set()


def test_other_window_activity_fences_already_completed_proactive_history_before_next_poll(chat, app):
    policy = ProactiveConversation()
    first, _, _, first_workers = chat(policy=policy)
    second, script, clock, workers = chat(Script([
        {'action': 'SPEAK', 'topic': 'A fresh weekend idea', 'cue': 'Ask one short new question.'}],
        [deep('Where would you enjoy a quiet afternoon?')]), policy=policy)
    arm(first, app)
    arm(second, app)
    clock.advance(30)
    until(lambda: bool(workers), second, app)
    old_turn = second._active
    assert old_turn is not None and second.automation._job is None
    second._timer.stop()
    workers[0].consumed(len(workers[0].pcm) // 2, final=True)
    second.speech.player._poll()
    old_turn.future.result(timeout=3)
    assert old_turn.mailbox.playback_evidence and old_turn.mailbox.cleanup_confirmed
    assert second._history == []
    first.input.setPlainText('A newer real conversation')
    second._poll()
    assert second.active_turn is None and second._history == []
    assert status(second, clock)['unanswered'] == 0 and first_workers == []
    assert len(script.calls('reflection')) == 1


@pytest.mark.parametrize('action', ['other_window_activity', 'close'])
def test_invalidated_or_closed_proactive_turn_keeps_main_provider_cleanup_failure(chat, app, action):
    policy = ProactiveConversation()
    first, _, _, first_workers = chat(policy=policy)
    second, script, clock, workers = chat(Script([
        {'action': 'SPEAK', 'topic': 'A new unfinished idea', 'cue': 'Ask a new practical question.'}]), policy=policy)
    arm(first, app)
    arm(second, app)
    clock.advance(30)
    until(lambda: bool(workers), second, app)
    old_turn = second._active
    assert old_turn is not None and second.automation._job is None
    second._timer.stop()
    script.cleanup_started.clear()
    script.cleanup_hold = Event()
    script.cleanup_failure = True
    try:
        workers[0].consumed(len(workers[0].pcm) // 2, final=True)
        second.speech.player._poll()
        assert script.cleanup_started.wait(3)
        if action == 'other_window_activity':
            first.input.setPlainText('A real newer message')
        else:
            second.close()
            second._poll()
        script.cleanup_hold.set()
        if action == 'other_window_activity':
            old_turn.future.result(timeout=3)
            second._poll()
        assert not second.shutdown(timeout=3)
        assert script.cleanup_failures and old_turn.mailbox.cleanup_confirmed is False
        assert old_turn.mailbox in second._failed_mailboxes and second._halted
        assert all(owner in old_turn.mailbox.retained_owners for owner in script.cleanup_failures)
        assert second._history == [] and first_workers == []
        assert not second._worker._thread.is_alive()
        assert 'private-provider-secret' not in second.status.text()
    finally:
        script.cleanup_hold.set()
