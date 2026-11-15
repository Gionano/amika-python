"""Qt fixture checks for visual guidance provenance and active turn retirement."""

import asyncio
from threading import Event
import time
from types import SimpleNamespace

import pytest

from amika.ui import conversation_automation
from amika.vision import context_lease
from amika.vision.context_lease import ContextLease
from test_conversation_automation import (
    app as app, chat as chat, Script, arm, deep, finish_voice_turn, send, surface, until,
)


@pytest.fixture
def visual_runtime(monkeypatch):
    runtime = SimpleNamespace(valid=True, capture=True)
    runtime.lease = ContextLease(
        {'requested': False, 'sources': [
            {'source': 'screen', 'status': 'current', 'description': 'Private visual fixture.'}]},
        object(), (('screen', 'fixture-selection', 'fixture-session', 1, 'current', 10),),
        time.monotonic() + 30)

    def current(lease):
        return lease is None or lease is runtime.lease and runtime.valid

    monkeypatch.setattr(conversation_automation, 'capture_context',
        lambda _: runtime.lease if runtime.capture and runtime.valid else None)
    monkeypatch.setattr(conversation_automation, 'context_current', current)
    monkeypatch.setattr(context_lease, 'context_current', current)
    return runtime


def reflect_again(window, script, clock, app, count):
    window.automation.user_activity(active=False)
    clock.advance(30)
    until(lambda: len(script.calls('reflection')) == count and window.automation._job is None,
          window, app)


def test_speak_generated_visual_plan_retracts_after_snapshot_retirement(chat, app, visual_runtime):
    script = Script([{'action': 'SPEAK', 'topic': 'New game preference',
        'cue': 'Ask about a favorite new game.', 'plan': ['PRIVATE_VISUAL_PLAN']}],
        [deep('Which new game would you enjoy?')])
    window, script, clock, _ = chat(script)
    arm(window, app)
    clock.advance(30)
    until(lambda: window.active_turn is not None, window, app)
    finish_voice_turn(window, app)
    assert window.automation.guidance()['plan'] == ('PRIVATE_VISUAL_PLAN',)
    assert window.automation._guidance_vision['plan'] is visual_runtime.lease
    visual_runtime.valid = False
    assert window.automation.guidance()['plan'] == ()
    assert 'PRIVATE_VISUAL_PLAN' not in str(window._history)


def test_visual_plan_survives_skip_and_nonvisual_hint_with_its_original_lease(chat, app, visual_runtime):
    script = Script([{'action': 'GUIDE', 'plan': ['PRIVATE_VISUAL_PLAN']},
        {'action': 'SKIP'}, {'action': 'GUIDE', 'hint': 'ORDINARY_HINT'}])
    window, script, clock, _ = chat(script)
    arm(window, app)
    clock.advance(30)
    until(lambda: window.automation.guidance()['plan'] == ('PRIVATE_VISUAL_PLAN',), window, app)
    visual_runtime.capture = False
    reflect_again(window, script, clock, app, 2)
    assert window.automation.guidance()['plan'] == ('PRIVATE_VISUAL_PLAN',)
    assert window.automation._guidance_vision['plan'] is visual_runtime.lease
    reflect_again(window, script, clock, app, 3)
    assert window.automation.guidance() == {'hint': 'ORDINARY_HINT', 'plan': ('PRIVATE_VISUAL_PLAN',)}
    assert window.automation._guidance_vision == {'plan': visual_runtime.lease}
    visual_runtime.valid = False
    assert window.automation.guidance() == {'hint': 'ORDINARY_HINT', 'plan': ()}


def test_consumed_visual_hint_keeps_persistent_plan_lease(chat, app, visual_runtime):
    script = Script([{'action': 'GUIDE', 'hint': 'PRIVATE_VISUAL_HINT', 'plan': ['PRIVATE_VISUAL_PLAN']}])
    window, script, clock, _ = chat(script)
    arm(window, app)
    clock.advance(30)
    until(lambda: window.automation.guidance()['hint'] == 'PRIVATE_VISUAL_HINT', window, app)
    script.surface_replies.append(surface('think', ''))
    script.replies.append(deep('A considered fixture answer.'))
    send(window, 'A real substantive question.')
    finish_voice_turn(window, app)
    assert window.automation.guidance() == {'hint': '', 'plan': ('PRIVATE_VISUAL_PLAN',)}
    assert window.automation._guidance_vision == {'plan': visual_runtime.lease}
    assert 'PRIVATE_VISUAL_HINT' in script.calls('llm')[0]['messages'][0]['content']
    visual_runtime.valid = False
    assert window.automation.guidance()['plan'] == ()
    assert 'PRIVATE_VISUAL' not in str(window._history)


def test_used_visual_guidance_retirement_invalidates_active_turn_without_committing_history(chat, app, visual_runtime):
    script = Script([{'action': 'GUIDE', 'hint': 'PRIVATE_VISUAL_HINT'}])
    window, script, clock, _ = chat(script)
    arm(window, app)
    clock.advance(30)
    until(lambda: window.automation.guidance()['hint'] == 'PRIVATE_VISUAL_HINT', window, app)
    window.voice_checkbox.setChecked(False)
    script.cleanup_started.clear()
    script.cleanup_hold = Event()
    script.surface_replies.append(surface('think', ''))
    script.replies.append(deep('An answer still awaiting provider cleanup.'))
    try:
        send(window, 'A real substantive question.')
        until(lambda: script.cleanup_started.is_set() and window._active.mailbox.guidance_consumed,
              window, app)
        turn = window._active
        assert visual_runtime.lease in turn.guidance_visual_leases
        visual_runtime.valid = False
        window._poll()
        assert turn.invalidated and turn.mailbox.is_set()
        assert not turn.future.done() and window._history == []
    finally:
        script.cleanup_hold.set()
    until(lambda: window.active_turn is None, window, app)
    assert window._history == [] and window.status.text() == window.labels['cancelled']


class HeldSurfaceScript(Script):
    def __init__(self):
        super().__init__()
        self.surface_started = Event()
        self.surface_release = Event()

    def factory(self):
        registry = super().factory()
        original_get = registry.get
        script = self

        def get(role):
            provider = original_get(role)
            if role != 'surface':
                return provider

            class HeldProvider:
                async def stream(self, request):
                    iterator = provider.stream(request)
                    try:
                        async for event in iterator:
                            yield event
                            if event['type'] == 'text':
                                script.surface_started.set()
                                while not script.surface_release.is_set() and not request['cancel_event'].is_set():
                                    await asyncio.sleep(.005)
                    finally:
                        await iterator.aclose()
            return HeldProvider()

        registry.get = get
        return registry


@pytest.mark.parametrize('mode', ['think', 'say'])
def test_pending_visual_guidance_retires_before_deep_admission(chat, app, visual_runtime, mode):
    script = HeldSurfaceScript()
    window, script, _, _ = chat(script)
    window.automation.policy.sessions[window.automation.session_id].hint = 'PRIVATE_VISUAL_HINT'
    window.automation._guidance_vision['hint'] = visual_runtime.lease
    script.surface_replies.append(surface(mode, 'An unrelated greeting.' if mode == 'say' else ''))
    send(window, 'A real user question.')
    try:
        until(lambda: script.surface_started.is_set(), window, app)
        turn = window._active
        assert not turn.mailbox.guidance_consumed and not turn.mailbox.is_set()
        assert visual_runtime.lease in turn.guidance_visual_leases
        visual_runtime.valid = False
        commentary_tick = window.vision_commentary.tick

        def checked_tick():
            assert turn.mailbox._guidance_invalidated
            assert window.automation.guidance()['hint'] == ''
            commentary_tick()

        window.vision_commentary.tick = checked_tick
        window._poll()
        window.vision_commentary.tick = commentary_tick
        assert not turn.mailbox.is_set() and not getattr(turn, 'invalidated', False)
    finally:
        script.surface_release.set()
    until(lambda: window.active_turn is None, window, app)
    assert not script.calls('llm') and not turn.mailbox.guidance_consumed
    assert all(registry.closed for registry in script.registries)
    if mode == 'think':
        assert window._history == [] and turn.mailbox.is_set()
        assert window.status.text() == window.labels['cancelled']
    else:
        assert not turn.mailbox.is_set() and window.status.text() == window.labels['completed']
        assert window._history[-1] == {'role': 'assistant', 'content': 'An unrelated greeting.'}
