"""GUI bridge admission and cleanup with pure source/worker fixtures."""

from concurrent.futures import Future
from types import SimpleNamespace

from amika.conversation.automation import Cancellation
from amika.conversation.proactive import ProactiveConversation
from amika.ui import vision_commentary
from amika.vision.commentary import CommentaryState


def rig():
    sources = {
        name: SimpleNamespace(active=name == 'screen', session_id=f'{name}-capture', generation=1,
                              prompt_version=0, accepted=None, recent=None, snapshot=lambda: {'freshness': 'recent'})
        for name in ('screen', 'webcam')
    }
    session = SimpleNamespace(closed=False, halted=False, continuous_vision=True, presence=SimpleNamespace(active=True),
        clock=lambda: 2100., sources=sources, slots={name: {'analysis_error': None} for name in sources},
        selection_snapshot=lambda: {name: {'active': source.active} for name, source in sources.items()},
        subscribe_selection=lambda callback: None)
    policy = ProactiveConversation()
    policy.register('chat-a', 0)
    policy.user_activity('chat-a', 0)
    window = SimpleNamespace(vision=SimpleNamespace(session=session), _halted=False, _closing=False,
        _active=None, language='en', voice_checkbox=SimpleNamespace(isChecked=lambda: True),
        automation=SimpleNamespace(policy=policy, session_id='chat-a', clock=lambda: 2.1),
        speech=SimpleNamespace(settled=True, player=SimpleNamespace(clock=SimpleNamespace(identity=None), retired=[])),
        input=SimpleNamespace(toPlainText=lambda: ''), voice_input=SimpleNamespace(busy=False),
        hearing=SimpleNamespace(busy=False), chat_vision=SimpleNamespace(busy=False))
    bridge = vision_commentary.VisionCommentary.__new__(vision_commentary.VisionCommentary)
    bridge.window, bridge.state = window, CommentaryState()
    bridge.checkbox = SimpleNamespace(isChecked=lambda: True)
    bridge.closed = bridge.halted = False
    bridge.retained_owners = []
    bridge._job = bridge._speech_ticket = bridge._session = bridge._observed_session = None
    bridge.status = SimpleNamespace(setText=lambda value: None)
    return bridge, sources['screen']


def observation(text, captured, generated, *, version=0):
    return SimpleNamespace(description=text, captured_at_ms=captured, verified_at_ms=captured,
                           generated_at_ms=generated, prompt_version=version)


def test_new_recent_description_reaches_source_window_once():
    bridge, source = rig()
    source.accepted = observation('older admitted scene', 1000., 1100.)
    source.recent = observation('newer admitted scene', 2000., 2050.)
    bridge._sync_sources()
    ticket = bridge.state.begin('screen', 2100., 1, [{'role': 'user', 'content': 'Comment on the game.'}])
    assert [entry.description for entry in ticket.entries] == ['older admitted scene', 'newer admitted scene']
    bridge.state.finish(ticket)
    bridge._sync_sources()
    assert not bridge.state._sources['screen']['entries']


def test_reconfigured_prompt_never_enters_commentary_window():
    bridge, source = rig()
    source.accepted = observation('retired prompt result', 1000., 1100., version=1)
    bridge._sync_sources()
    assert not bridge.state._sources['screen']['entries']


def test_pending_commentary_survives_monitor_close_and_cancels_with_continuous_vision():
    bridge, source = rig()
    session = bridge.window.vision.session
    source.accepted = observation('first scene', 1000., 1100.)
    now = bridge._sync_sources()
    activity = bridge.window.automation.policy._sequence
    history = [{'role': 'user', 'content': 'Comment on the game.'}]
    ticket = bridge.state.begin('screen', now, activity, history)
    assert ticket is not None
    cancellation = Cancellation()
    bridge._job = {'ticket': ticket, 'cancellation': cancellation}

    session.presence.active = False
    bridge._source_changed('screen', 'presence')
    assert bridge._current(ticket, now)
    assert not cancellation.is_set()

    session.continuous_vision = False
    bridge._source_changed('screen', 'analysis')
    assert cancellation.is_set()
    assert not bridge._current(ticket, now)
    assert bridge.state.finish(ticket)
    session.clock = lambda: 33000.
    source.accepted = observation('next scene', 32000., 32050.)
    now = bridge._sync_sources()
    assert bridge.state.begin('screen', now, activity, history) is None


def test_analysis_error_retires_only_the_affected_commentary_source():
    bridge, screen = rig()
    session = bridge.window.vision.session
    camera = session.sources['webcam']
    camera.active = True
    screen.accepted = observation('game started', 1000., 1100.)
    camera.accepted = observation('a painting', 2000., 2050.)
    now = bridge._sync_sources()
    activity = bridge.window.automation.policy._sequence
    history = [{'role': 'user', 'content': 'Comment on what you see.'}]
    ticket = bridge.state.begin('screen', now, activity, history)
    assert bridge._current(ticket, now)

    session.slots['screen']['analysis_error'] = 'PROVIDER_UNAVAILABLE'
    bridge._sync_sources()
    assert not bridge._current(ticket, now)
    assert bridge.state.finish(ticket)
    camera_ticket = bridge.state.begin('webcam', now, activity, history)
    assert bridge._current(camera_ticket, now)


def test_stopped_service_does_not_release_blocked_executor_owner(monkeypatch):
    bridge, source = rig()
    source.accepted = observation('admitted scene', 1000., 1100.)
    bridge._sync_sources()
    ticket = bridge.state.begin('screen', 2100., 1, [{'role': 'user', 'content': 'Comment on the game.'}])
    future = Future()
    future.set_result(SimpleNamespace(code=None, state='completed', decision={'action': 'SKIP'}, tts_available=True))
    owner = SimpleNamespace(close=lambda timeout: False)
    bridge._job = {'ticket': ticket, 'future': future, 'worker': owner,
        'service': SimpleNamespace(active=False, drain_cleanup=lambda: ()),
        'cancellation': SimpleNamespace(is_set=lambda: False, cancel=lambda: None)}
    clock = SimpleNamespace(now=10.)
    monkeypatch.setattr(vision_commentary, 'time', SimpleNamespace(monotonic=lambda: clock.now))
    bridge.tick()
    assert bridge.busy and owner not in bridge.retained_owners
    clock.now = 13.1
    bridge.tick()
    assert bridge.halted and owner in bridge.retained_owners and not bridge.settled
