"""Native chat/voice ownership with real decoding and synthetic device progress."""

import asyncio
from io import BytesIO
import os
from threading import get_ident
import time
import wave

import pytest
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from amika.audio.wasapi_player import WasapiPcmPlayer
from amika.core.paths import AppPaths
from amika.ui.avatar_playback import AvatarPlaybackRelay
from amika.ui.chat_window import ChatWindow
from amika.ui.setup_window import SetupWindow
from test_avatar_playback_relay import Proxy, Worker
from test_coordinator import FixtureRegistry, deep, surface


os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')


def audio():
    buffer = BytesIO()
    with wave.open(buffer, 'wb') as output:
        output.setnchannels(1)
        output.setsampwidth(2)
        output.setframerate(24000)
        output.writeframes(b'\x01\x02' * 2400)
    return buffer.getvalue()


class VoiceRegistry(FixtureRegistry):
    def __init__(self, reaction=None, answer=None):
        super().__init__(surface('say+think', reaction or 'First reaction.'),
            deep(answer or 'First reaction. Second answer.'))
        self.tts_requests = []
        self.tts_closed = 0
        self.registry_closed = False
        self.provider_threads = []

    def get(self, role):
        if role != 'tts':
            return super().get(role)
        registry = self
        class Voice:
            async def stream(self, request):
                registry.provider_threads.append(get_ident())
                registry.tts_requests.append(request)
                try:
                    data = audio()
                    for index in range(0, len(data), 113):
                        if request['cancel_event'].is_set():
                            return
                        yield {'type': 'audio', 'format': 'wav', 'data': data[index:index + 113]}
                        await asyncio.sleep(0)
                finally:
                    registry.tts_closed += 1
        return Voice()

    async def aclose(self):
        self.registry_closed = True


@pytest.fixture(scope='module')
def app():
    return QApplication.instance() or QApplication(['voice-chat-tests'])


def until(predicate, app, timeout=3):
    deadline = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() >= deadline:
            raise AssertionError('Native voice-chat fixture did not settle.')
        app.processEvents()
        QTest.qWait(5)
    app.processEvents()


@pytest.fixture
def chat(tmp_path, app):
    owners = []
    def create(registry=None, factory=None):
        registry = registry or VoiceRegistry()
        workers = []
        def worker_factory(*args):
            worker = Worker(*args)
            workers.append(worker)
            return worker
        player = WasapiPcmPlayer(worker_factory=worker_factory)
        proxy = Proxy()
        relay = AvatarPlaybackRelay(player, proxy)
        window = ChatWindow(AppPaths(tmp_path), registry_factory=factory or (lambda: registry),
            player=player, relay=relay)
        owners.append((window, player, relay))
        return window, registry, workers, proxy
    yield create
    for window, player, relay in owners:
        assert window.shutdown() or window._halted
        assert not window._worker._thread.is_alive()
        relay.close()
        assert player.close()
        window.deleteLater()
        relay.deleteLater()
        player.deleteLater()
    app.processEvents()


def send(window, *, voice=True, text='Question'):
    window.voice_checkbox.setChecked(voice)
    window.input.setPlainText(text)
    assert window.send()


def drain(window):
    worker = window.speech.player.worker
    assert worker is not None
    worker.consumed(len(worker.pcm) // 2, final=True)
    window.speech.player._poll()


def test_voice_defaults_off_and_opening_has_no_provider_or_audio_effects(chat, tmp_path):
    calls = []
    window, registry, workers, _ = chat(factory=lambda: calls.append('unexpected'))
    assert not window.voice_checkbox.isChecked()
    assert calls == [] and registry.tts_requests == [] and workers == []
    assert window.speech.player.clock.identity is None
    assert not tmp_path.joinpath('settings.json').exists()
    assert not tmp_path.joinpath('secrets.dat').exists()


def test_voice_off_send_keeps_text_usable_without_synthesis_or_device(chat, app):
    window, registry, workers, _ = chat()
    send(window, voice=False)
    until(lambda: window.active_turn is None, app)
    assert window._history[-1]['content'] == 'First reaction. Second answer.'
    assert registry.tts_requests == [] and workers == []
    assert window.send_button.isEnabled() and registry.registry_closed


def test_staged_text_generation_continues_while_first_playback_is_pending(chat, app):
    window, registry, workers, _ = chat()
    gui_thread = get_ident()
    send(window)
    until(lambda: workers and any(event['type'] == 'conversation_done'
        for event in window._active.metadata), app)
    assert window._active.text == 'First reaction. Second answer.'
    assert [item['role'] for item in registry.requests] == ['surface', 'llm']
    assert len(workers) == 1 and not workers[0].stopped
    assert window._history == [] and window.active_turn is not None
    assert not window.send_button.isEnabled() and not window._active.future.done()
    assert all(thread != gui_thread for thread in registry.provider_threads)
    drain(window)
    until(lambda: len(workers) == 2, app)
    assert [request['sentenceIndex'] for request in registry.tts_requests] == [0, 1]
    drain(window)
    until(lambda: window.active_turn is None, app)
    assert window._history[-1]['content'] == 'First reaction. Second answer.'
    assert registry.tts_closed == 2 and registry.registry_closed


def test_final_chat_turn_waits_for_device_drain_and_native_cleanup(chat, app):
    registry = VoiceRegistry()
    registry.responses['surface'] = surface('say', 'Only reply.')
    window, _, workers, _ = chat(registry)
    send(window)
    until(lambda: workers and any(event['type'] == 'conversation_done'
        for event in window._active.metadata), app)
    worker = workers[0]
    total = len(worker.pcm) // 2
    worker.consumed(total)
    window.speech.player._poll()
    app.processEvents()
    assert window.active_turn is not None and window._history == []
    worker.consumed(total, final=True)
    worker.result = None
    worker.stopped = False
    window.speech.player._poll()
    assert window.active_turn is not None and window._history == []
    worker.consumed(total, final=True)
    window.speech.player._poll()
    until(lambda: window.active_turn is None, app)
    assert window._history[-1]['content'] == 'Only reply.'
    assert window.send_button.isEnabled()


def test_mute_and_reenable_leave_current_turn_muted_but_next_turn_can_speak(chat, app):
    window, registry, workers, _ = chat()
    send(window)
    until(lambda: workers, app)
    turn, mailbox = window.active_turn, window._active.mailbox
    first = workers[0]
    window.voice_checkbox.setChecked(False)
    window.voice_checkbox.setChecked(True)
    assert mailbox.voice_muted and first.cancelled
    until(lambda: window._active.future.done(), app)
    assert window.active_turn == turn and not window.speech.settled
    first.close()
    until(lambda: window.active_turn is None, app)
    assert window.status.text() == window.labels['muted']
    assert len(workers) == 1 and len(registry.tts_requests) == 1
    send(window, text='Next question')
    until(lambda: len(workers) == 2, app)
    assert not window._active.mailbox.voice_muted
    drain(window)
    until(lambda: len(workers) == 3, app)
    drain(window)
    until(lambda: window.active_turn is None, app)


def test_cancel_finishes_provider_work_before_native_device_later_settles(chat, app):
    window, registry, workers, _ = chat()
    send(window)
    until(lambda: workers, app)
    first, turn = workers[0], window.active_turn
    assert window.cancel()
    until(lambda: window._active.future.done(), app)
    assert registry.registry_closed and first.cancelled and not first.stopped
    assert window.active_turn == turn and not window.send_button.isEnabled()
    first.close()
    until(lambda: window.active_turn is None, app)
    assert window._history == [] and window.send_button.isEnabled()


def test_close_keeps_polling_after_chat_worker_stops_until_device_settles(chat, app):
    window, _, workers, _ = chat()
    send(window)
    until(lambda: workers, app)
    first = workers[0]
    window.close()
    until(lambda: window._worker_closed, app)
    assert first.cancelled and not first.stopped
    assert not window.speech.settled and window._timer.isActive()
    first.close()
    until(lambda: window.speech.settled and window._active is None, app)
    assert not window._timer.isActive()


def test_setup_injects_one_shared_native_player_and_avatar_relay(tmp_path, app):
    players = []
    def player_factory(parent):
        player = WasapiPcmPlayer(parent, worker_factory=Worker)
        players.append(player)
        return player
    setup = SetupWindow(AppPaths(tmp_path), player_factory=player_factory)
    try:
        until(lambda: setup._settings_pending is None and setup._avatar_pair_ready
              and not setup.avatar_runtime.busy, app, timeout=5)
        assert setup._settings_ready
        setup.base_url.setText('http://127.0.0.1:8000/v1')
        setup.chat_model.setText('fixture-model')
        assert setup._save_chat() is False
        saved = setup._settings_pending['future']
        until(lambda: setup._settings_pending is None, app, timeout=5)
        assert saved.result()['document']['slots']['llm']['model'] == 'fixture-model'
        setup._open_chat()
        assert len(players) == 1
        assert setup.chat_window.speech.player is setup.playback_player
        assert setup.chat_window.speech.relay is setup.playback_relay
        assert not setup.chat_window.voice_checkbox.isChecked()
        assert setup.playback_player.worker is None
    finally:
        setup.close()
        assert setup.shutdown_avatar_loading()
        setup.deleteLater()
        app.processEvents()
