"""Real Qt widgets and owned asyncio thread with deterministic provider fixtures."""

import asyncio
from copy import deepcopy
import os
from threading import Event, get_ident
import time
from types import SimpleNamespace

import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QInputMethod, QInputMethodEvent, QPalette, QTextCursor
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from amika.conversation.text_chat import StreamUpdate
from amika.core.paths import AppPaths
from amika.providers import ProviderError
from amika.ui.chat_window import ChatWindow
from test_text_chat import Provider, Registry
from test_coordinator import FixtureRegistry, deep, surface


os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication(["amika-chat-tests"])


def until(predicate, app, timeout=3):
    deadline = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() >= deadline:
            raise AssertionError("The owned chat fixture did not settle.")
        app.processEvents()
        QTest.qWait(5)
    app.processEvents()


class GatedProvider(Provider):
    def __init__(self):
        super().__init__()
        self.release = Event()
        self.entered = Event()
        self.thread = None

    async def stream(self, request):
        self.thread = get_ident()
        self.requests.append({'messages': deepcopy(request['messages'])})
        try:
            yield {'type': 'text', 'delta': '<b>First</b>'}
            self.entered.set()
            while not self.release.is_set() and not request['cancel_event'].is_set():
                await asyncio.sleep(.005)
            # Even a provider that produces a final late value cannot bypass cancellation.
            yield {'type': 'text', 'delta': ' final'}
            yield {'type': 'done'}
        finally:
            self.closed = True


@pytest.fixture
def chat(tmp_path, app):
    owners = []
    def create(factory=None, **kwargs):
        window = ChatWindow(AppPaths(tmp_path), registry_factory=factory or
            (lambda: Registry(Provider([{'type': 'text', 'delta': 'answer'}, {'type': 'done'}]))), **kwargs)
        owners.append(window)
        return window
    yield create
    for window in owners:
        cleaned = window.shutdown()
        assert cleaned or window._halted
        assert not window._worker._thread.is_alive()
        window.deleteLater()
    app.processEvents()


def test_opening_chat_never_loads_credentials_or_contacts_a_provider(chat, tmp_path):
    calls = []
    window = chat(lambda: calls.append('forbidden'))
    assert calls == [] and window.active_turn is None
    assert not tmp_path.joinpath('settings.json').exists()
    assert not tmp_path.joinpath('secrets.dat').exists()
    assert window.send_button.isEnabled() and not window.stop_button.isEnabled()


@pytest.mark.parametrize('language,entry,camera,screen,both', [
    ('en', 'Camera', 'Camera active', 'Screen active', 'Screen active\nCamera active'),
    ('id', 'Kamera', 'Kamera aktif', 'Layar aktif', 'Layar aktif\nKamera aktif'),
])
def test_chat_vision_status_follows_live_frames_with_the_monitor_closed(chat, app, language, entry,
                                                                        camera, screen, both):
    from amika.vision.session import VisionSession
    from test_vision_session import Capture, Clock

    workers = []

    def capture(**kwargs):
        worker = Capture(**kwargs)
        workers.append(worker)
        return worker

    def session_factory(registry_factory):
        return VisionSession(registry_factory, capture_factory=capture, clock=Clock())

    window = chat(language=language, vision_session_factory=session_factory)
    window.resize(900, 600)
    window.show()
    window.vision.set_permissions(True, False, True)
    button = window.sidebar.share
    until(lambda: button.text() == entry and button.isEnabled(), app)
    assert button.sizeHint().width() <= button.width()
    button.click()
    monitor = window.vision.monitors[-1]
    session = monitor.session
    assert not workers
    try:
        assert session.set_source('webcam', True, b'fixture-camera')
        session.tick()
        window.sidebar.update_state()
        assert button.text() == entry
        monitor.close()
        workers[0].emit()
        until(lambda: button.text() == camera, app)
        button.click()
        reopened = window.vision.monitors[-1]
        assert reopened.isVisible() and reopened.session is session and len(workers) == 1
        window.vision.set_permissions(True, True, True)
        assert session.set_source('screen', True, (0, 0, 64, 48))
        session.tick()
        reopened.close()
        workers[1].emit()
        until(lambda: button.text() == both, app)
        assert button.sizeHint().width() <= button.width()
        assert button.accessibleName() == both.replace('\n', ', ')
        assert session.set_source('webcam', False)
        until(lambda: button.text() == screen, app)
        window.vision.set_permissions(True, False, False)
        until(lambda: not button.isEnabled(), app)
        assert not button.property('sharing') and all(worker.cancelled for worker in workers)
    finally:
        for worker in workers:
            worker.stop()


def test_streamed_bubble_is_plain_text_and_gui_remains_responsive(chat, app):
    provider = GatedProvider()
    registry = Registry(provider)
    window = chat(lambda: registry)
    owner_thread = get_ident()
    window.input.setPlainText('question')
    assert window.send()
    until(lambda: window._active is not None and window._active.text == '<b>First</b>', app)
    assert provider.thread != owner_thread
    assert window._active.bubble.body.toPlainText() == '<b>First</b>'
    assert not window.send_button.isEnabled() and window.stop_button.isEnabled()
    assert window._history == []
    provider.release.set()
    until(lambda: window.active_turn is None, app)
    assert window._bubbles[-1].body.toPlainText() == '<b>First</b> final'
    assert window._history == [{'role': 'user', 'content': 'question'},
        {'role': 'assistant', 'content': '<b>First</b> final'}]
    assert registry.closed and provider.closed and window.send_button.isEnabled()


def test_cancel_suppresses_late_text_and_excludes_partial_context(chat, app):
    provider = GatedProvider()
    registries = [Registry(provider), Registry(Provider([{'type': 'text', 'delta': 'new'}, {'type': 'done'}]))]
    calls = []
    def factory():
        registry = registries[len(calls)]
        calls.append(registry)
        return registry
    captions = []
    session = SimpleNamespace(closed=False, is_suspended=False,
                              window=SimpleNamespace(set_caption=captions.append))
    window = chat(factory, avatar_session=lambda: session)
    window.input.setPlainText('old question')
    assert window.send()
    until(lambda: window._active is not None and window._active.text == '<b>First</b>', app)
    assert captions[-1] == '<b>First</b>'
    old = window._active.command
    assert window.cancel()
    assert captions[-1] == ''
    assert not window.send()  # No new provider until the previous stream has closed.
    until(lambda: window.active_turn is None, app)
    assert captions[-1] == ''
    assert window._history == [] and provider.closed and registries[0].closed
    assert window._bubbles[-1].body.toPlainText() == '<b>First</b>'
    window.input.setPlainText('new question')
    assert window.send()
    assert not window._accept(StreamUpdate(old.command_id, old.generation, 999,
        'stale', 'completed'))
    until(lambda: window.active_turn is None, app)
    assert captions[-1] == 'new' and all('stale' not in value for value in captions)
    assert registries[1].provider.requests[0]['messages'][1:] == [{'role': 'user', 'content': 'new question'}]
    assert window._bubbles[-1].body.toPlainText() == 'new'


def test_active_caption_does_not_transfer_to_replacement_renderer(chat, app):
    provider = GatedProvider()
    captions, replacement = [], []
    session = SimpleNamespace(closed=False, is_suspended=False,
                              window=SimpleNamespace(set_caption=captions.append))
    window = chat(lambda: Registry(provider), avatar_session=lambda: session)
    window.input.setPlainText('question')
    assert window.send()
    until(lambda: captions, app)
    session.window = SimpleNamespace(set_caption=replacement.append)
    provider.release.set()
    until(lambda: window.active_turn is None, app)
    assert not replacement and captions == ['<b>First</b>']
    assert window._bubbles[-1].body.toPlainText() == '<b>First</b> final'


def test_overlay_shows_localized_microphone_mute_without_enabling_microphone(chat):
    captions = []
    session = SimpleNamespace(closed=False, is_suspended=False,
                              window=SimpleNamespace(set_caption=captions.append))
    window = chat(language='id', avatar_session=lambda: session)
    window.set_microphone_muted(True)
    window.set_microphone_muted(False)
    assert captions == ['Mikrofon dibisukan.', 'Pembisuan mikrofon dilepas.']
    assert not window.voice_input.checkbox.isChecked()


def test_visible_failure_keeps_retry_draft_and_never_echoes_vendor_details(chat, app):
    registry = Registry(Provider(failure=RuntimeError('private-key private-provider-address')))
    window = chat(lambda: registry)
    window.input.setPlainText('question')
    assert window.send()
    until(lambda: window.active_turn is None, app)
    assert 'private' not in window.status.text()
    assert window.input.toPlainText() == 'question'
    assert window._history == [] and window.send_button.isEnabled()


@pytest.mark.parametrize('code', ['AUTH', 'TIMEOUT', 'UNCONFIGURED'])
def test_provider_errors_are_visible_and_translated(chat, app, code):
    window = chat(lambda: Registry(Provider(failure=ProviderError(code))), language='id')
    window.input.setPlainText('question')
    assert window.send()
    until(lambda: window.active_turn is None, app)
    assert window.status.text() and 'Provider' not in window.status.text()
    assert window._history == []


def test_cleanup_failure_fences_new_work_and_keeps_owner_for_shutdown_evidence(chat, app):
    registry = Registry(Provider([{'type': 'text', 'delta': 'answer'}, {'type': 'done'}]), cleanup_error=True)
    window = chat(lambda: registry)
    window.input.setPlainText('question')
    assert window.send()
    until(lambda: window.active_turn is None, app)
    assert window._halted and not window.send_button.isEnabled()
    assert window._failed_mailboxes[0].retained_owners == [registry]
    assert window._history == [] and not window.shutdown()


def test_close_cancels_the_stream_without_publishing_or_blocking_gui(chat, app):
    provider = GatedProvider()
    registry = Registry(provider)
    window = chat(lambda: registry)
    window.input.setPlainText('question')
    assert window.send()
    until(lambda: provider.entered.is_set(), app)
    window.close()
    assert window._closing and not window.send()
    until(lambda: window._worker_closed, app)
    assert provider.closed and registry.closed and window._history == []
    assert window.shutdown()


def test_clear_chat_and_completed_context_keep_turn_generations_independent(chat, app):
    requests = []
    def factory():
        provider = Provider([{'type': 'text', 'delta': 'answer'}, {'type': 'done'}])
        requests.append(provider)
        return Registry(provider)
    window = chat(factory)
    for text in ('first', 'second'):
        window.input.setPlainText(text)
        assert window.send()
        until(lambda: window.active_turn is None, app)
    assert requests[1].requests[0]['messages'][1:] == [
        {'role': 'user', 'content': 'first'}, {'role': 'assistant', 'content': 'answer'},
        {'role': 'user', 'content': 'second'}]
    generation = window._generation
    assert window.clear_chat()
    assert window._generation > generation and window._history == [] and window._bubbles == []


def test_invalid_utf8_and_oversized_input_never_reach_worker(chat):
    calls = []
    window = chat(lambda: calls.append('forbidden'))
    window.input.setPlainText('x' * 32769)
    assert not window.send() and calls == [] and window.active_turn is None


def test_structured_bubble_retains_only_completed_private_metadata_and_clean_display(chat, app):
    raw = ('{"segments":[{"register":"polite","emotion":"sayang","text":"Hello [unknown]!"}],'
        '"reflectionRequest":"private guidance"}')
    window = chat(lambda: Registry(Provider([{'type': 'text', 'delta': raw}, {'type': 'done'}])))
    window.input.setPlainText('question')
    assert window.send()
    until(lambda: window.active_turn is None, app)
    bubble = window._bubbles[-1]
    assert bubble.body.toPlainText() == 'Hello !' and window._history[-1]['content'] == 'Hello !'
    assert any(event.get('reflectionRequest') == 'private guidance' for event in bubble.reply_events)
    assert any(event.get('register') == 'polite' for event in bubble.reply_events)
    assert window.clear_chat() and not window._history


def test_failed_stream_never_attaches_partial_tone_or_private_reflection_to_bubble(chat, app):
    raw = '{"segments":[{"emotion":"marah","text":"Partial."}],"reflectionRequest":"private"}'
    window = chat(lambda: Registry(Provider([{'type': 'text', 'delta': raw}], ProviderError('TIMEOUT'))))
    window.input.setPlainText('question')
    assert window.send()
    until(lambda: window.active_turn is None, app)
    assert window._bubbles[-1].body.toPlainText() == 'Partial.'
    assert not window._bubbles[-1].reply_events and not window._history


def test_native_surface_and_deep_bubbles_share_one_completed_history_pair(chat, app):
    class Registry(FixtureRegistry):
        async def aclose(self):
            pass
    registry = Registry(surface('say+think', 'Aku dengar.'), deep('Aku dengar. Kita lanjutkan.'))
    window = chat(lambda: registry)
    window.input.setPlainText('question')
    assert window.send()
    until(lambda: window.active_turn is None, app)
    assert [bubble.body.toPlainText() for bubble in window._bubbles] == ['question', 'Aku dengar.', 'Kita lanjutkan.']
    assert window._history == [{'role': 'user', 'content': 'question'},
        {'role': 'assistant', 'content': 'Aku dengar. Kita lanjutkan.'}]
    assert window._bubbles[1].reply_events and window._bubbles[2].reply_events


def test_silent_native_turn_creates_no_empty_assistant_context(chat, app):
    class Registry(FixtureRegistry):
        async def aclose(self):
            pass
    window = chat(lambda: Registry(surface('say', '', 'not-for-me'), deep('Must not call.')))
    window.input.setPlainText('quiet')
    assert window.send()
    until(lambda: window.active_turn is None, app)
    assert window._history == [] and len(window._bubbles) == 1
    assert window.status.text() == window.labels['silent']


def test_deep_failure_retains_delivered_surface_and_shows_stage_warning(chat, app):
    class Registry(FixtureRegistry):
        async def aclose(self):
            pass
    window = chat(lambda: Registry(surface('say+think', 'Aku dengar.'), ProviderError('TIMEOUT')))
    window.input.setPlainText('question')
    assert window.send()
    until(lambda: window.active_turn is None, app)
    assert window._history[-1]['content'] == 'Aku dengar.'
    assert window.status.text() == window.labels['partial'] and window.send_button.isEnabled()


def test_composer_enter_shift_enter_and_ime_commit(chat, app, monkeypatch):
    provider = GatedProvider()
    window = chat(lambda: Registry(provider))
    window.show()
    composer = window.input
    composer.setFocus()
    QTest.keyClick(composer, Qt.Key.Key_Return)
    assert window.active_turn is None and composer.toPlainText() == ''
    composer.setPlainText('line')
    composer.moveCursor(QTextCursor.MoveOperation.End)
    QTest.keyClick(composer, Qt.Key.Key_Return, Qt.KeyboardModifier.ShiftModifier)
    assert composer.toPlainText() == 'line\n' and window.active_turn is None

    # The native input method responds to the commit request with its composed text.
    def commit(_ime):
        event = QInputMethodEvent()
        event.setCommitString('魔女')
        QApplication.sendEvent(composer, event)

    QApplication.sendEvent(composer, QInputMethodEvent('まじょ', []))
    monkeypatch.setattr(QInputMethod, 'commit', commit)
    QTest.keyClick(composer, Qt.Key.Key_Return)
    assert composer.toPlainText() == 'line\n魔女' and window.active_turn is None
    QTest.keyClick(composer, Qt.Key.Key_Return)
    until(lambda: window._active is not None and provider.entered.is_set(), app)
    assert window._active.user_text == 'line\n魔女'
    assert window.stop_button.isVisible() and not window.send_button.isVisible()
    window.stop_button.click()
    until(lambda: window.active_turn is None, app)
    assert window.status.text() == window.labels['cancelled']
    assert window.send_button.isVisible() and not window.stop_button.isVisible()


def test_transcript_tracks_latest_and_holds_older_reading_position(chat, app):
    window = chat()
    window.resize(1280, 540)
    window.show()
    log = window.sidebar.log
    bar = log.verticalScrollBar()
    for i in range(14):
        window._bubble('Amika', f'{i}. A conversation message.')
    until(lambda: bar.maximum() > 200 and bar.value() == bar.maximum(), app)
    bar.setValue(20)
    reader_position = bar.value()
    newest = window._bubble(window.labels['you'], 'Read later.')
    newest.append(' A fresh reply while looking at older messages.')
    until(window.sidebar.new_messages.isVisible, app)
    assert bar.value() == reader_position
    window.sidebar.new_messages.click()
    until(lambda: not window.sidebar.new_messages.isVisible() and bar.value() == bar.maximum(), app)
    newest.append(' More content.' * 30)
    until(lambda: bar.value() == bar.maximum() and newest.body.verticalScrollBar().maximum() == 0, app)
    assert window.clear_chat()
    assert window.sidebar.empty_title.isVisible() and not window.sidebar.new_messages.isVisible()


@pytest.mark.parametrize('base,ink', [('#222222', '#ffffff'), ('#ffffff', '#111111')])
def test_sidebar_colors_alignment_wrapping_and_pinned_composer(chat, app, base, ink):
    previous = QPalette(app.palette())
    palette = QPalette(previous)
    for role in (QPalette.ColorRole.Window, QPalette.ColorRole.Base):
        palette.setColor(role, QColor(base))
    for role in (QPalette.ColorRole.WindowText, QPalette.ColorRole.Text):
        palette.setColor(role, QColor(ink))
    app.setPalette(palette)
    try:
        window = chat()
        window.resize(1600, 800)
        window.show()
        # Windows can constrain a requested size to the scaled monitor's work area.
        until(lambda: window.sidebar.width() == max(280, window.width() // 5), app)
        first = window._bubble('Amika', 'Hello')
        second = window._bubble(window.labels['you'], 'Hi')
        until(lambda: second.x() > first.x() and first.isVisible(), app)
        for bubble, fill in ((first, '#ffffff'), (second, '#f0eaf8')):
            image = bubble.grab().toImage()
            assert image.pixelColor(image.width() // 2, image.height() - 5).name() == fill
            assert bubble.body.palette().color(QPalette.ColorRole.Text).name() == '#30283d'
            assert bubble.body.textInteractionFlags() & Qt.TextInteractionFlag.TextSelectableByMouse
        assert window.sidebar.grab().toImage().pixelColor(1, 1).name() == '#f7f4fc'
        unbroken = window._bubble('Amika', 'longword' * 160)
        window.resize(856, 460)
        window.sidebar.controls.button.click()
        until(lambda: window.sidebar.width() == 280 and unbroken.height() >= unbroken.body.height()
              and unbroken.body.height() > 200, app)
        assert window.input.isVisible() and window.sidebar.controls.panel.isVisible()
        assert window.sidebar.controls.panel.verticalScrollBar().maximum() > 0
        assert window.input.geometry().bottom() < window.sidebar.height()
        assert unbroken.width() <= window.sidebar.log.viewport().width()
        assert unbroken.body.horizontalScrollBar().maximum() == 0
        assert unbroken.body.verticalScrollBar().maximum() == 0
        window.sidebar.activity.button.click()
        assert window.sidebar.activity.panel.isVisible() and not window.sidebar.controls.panel.isVisible()
        assert window.input.isVisible()
    finally:
        app.setPalette(previous)
