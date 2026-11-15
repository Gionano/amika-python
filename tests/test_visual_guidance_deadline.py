"""Frozen visual guidance expires on its worker even while Qt is not polling."""

import asyncio
import json
import math
import time

import pytest

from amika.conversation.text_chat import (
    StreamMailbox, chat_command, command_messages, proactive_command, stream_chat,
)
from amika.core.messages import Command
from amika.core.paths import AppPaths
from amika.providers import ProviderError
from test_coordinator import FixtureRegistry, deep, surface
from test_speech import Registry as VoiceRegistry, packet, ready


class Registry(FixtureRegistry):
    def __init__(self, surface_reply=None, deep_reply=None):
        super().__init__(surface_reply, deep_reply)
        self.registry_closed = False

    async def aclose(self):
        self.registry_closed = True


def command(*, deadline=None, voice=False):
    return chat_command('turn', 1, [{'role': 'user', 'content': 'Original user question.'}],
        voice=voice, guidance={'hint': 'Fresh visual hint.', 'plan': ['Fresh visual plan.']},
        guidance_deadline=deadline)


def run(selected, registry):
    mailbox = StreamMailbox(selected)
    asyncio.run(stream_chat(selected, mailbox, lambda: registry))
    return mailbox, mailbox.drain()


@pytest.mark.parametrize('deadline', [-1, True, 'soon', math.inf, math.nan, 10 ** 400])
def test_guidance_deadline_rejects_nonfinite_or_nonabsolute_values(deadline):
    with pytest.raises(ProviderError):
        command(deadline=deadline)


@pytest.mark.parametrize('guide', [None, {}, {'hint': ' '}, {'plan': []}, {'plan': [' ']}])
def test_chat_deadline_requires_nonempty_visual_guidance(guide):
    with pytest.raises(ProviderError):
        chat_command('turn', 1, [{'role': 'user', 'content': 'Question'}],
            guidance=guide, guidance_deadline=100)


def test_expired_unused_visual_guide_does_not_cancel_surface_only_speech():
    registry = Registry(surface('say', 'A greeting unrelated to vision.'), RuntimeError('Must not run'))
    mailbox, update = run(command(deadline=0), registry)
    assert update.state == 'completed' and not mailbox.is_set() and not mailbox.guidance_consumed
    assert [request['role'] for request in registry.requests] == ['surface']
    assert 'Fresh visual hint.' not in registry.requests[0]['messages'][0]['content']
    assert registry.registry_closed and mailbox.cleanup_confirmed


def test_unused_expired_guide_cannot_interrupt_surface_only_native_voice_acknowledgment():
    async def check():
        registry = VoiceRegistry()
        registry.responses['surface'] = surface('say', 'A greeting unrelated to vision.')
        selected = command(deadline=0, voice=True)
        mailbox = StreamMailbox(selected)
        task = asyncio.create_task(stream_chat(selected, mailbox, lambda: registry))
        await ready(lambda: mailbox._audio is not None)
        await asyncio.sleep(.02)
        assert not mailbox.is_set() and not mailbox.guidance_consumed
        update = mailbox.drain()
        audio = update.audio[0]
        assert mailbox.claim_audio(audio)
        assert mailbox.audio_result(audio.request_id, True, 'played')
        await asyncio.wait_for(task, 1)
        assert mailbox.drain().state == 'completed'
        assert [request['role'] for request in registry.requests] == ['surface']
        assert registry.registry_closed and mailbox.cleanup_confirmed
    asyncio.run(check())


def test_delayed_surface_cannot_begin_deep_with_expired_frozen_visual_guide():
    async def delayed_surface(request):
        assert not request['cancel_event'].is_set(), 'Unused guidance expired surface speech.'
        await asyncio.sleep(.02)
        yield {'type': 'text', 'delta': surface('say+think', 'A brief acknowledgement.')}
        yield {'type': 'done'}
    registry = Registry(delayed_surface, RuntimeError('Expired guidance reached the deep provider'))
    mailbox, update = run(command(deadline=0), registry)
    assert update.state == 'cancelled' and update.code == 'ABORTED'
    assert mailbox.guidance_consumed and mailbox.is_set()
    assert [request['role'] for request in registry.requests] == ['surface']
    assert registry.closed == ['surface'] and registry.registry_closed and mailbox.cleanup_confirmed


def test_worker_timer_cancels_held_guided_provider_without_gui_ticks():
    async def check():
        entered = asyncio.Event()
        async def held_deep(request):
            entered.set()
            assert 'Fresh visual hint.' in request['messages'][0]['content']
            await request['cancel_event'].wait()
            yield {'type': 'text', 'delta': deep('Forbidden late visual reply.')}
            yield {'type': 'done'}
        registry = Registry(surface('think', ''), held_deep)
        selected = command(deadline=time.monotonic() + .08)
        mailbox = StreamMailbox(selected)
        task = asyncio.create_task(stream_chat(selected, mailbox, lambda: registry))
        await asyncio.wait_for(entered.wait(), 1)
        assert mailbox.guidance_consumed
        await asyncio.wait_for(task, 1)
        update = mailbox.drain()
        assert update.state == 'cancelled' and 'Forbidden late visual reply.' not in update.delta
        assert not update.metadata and registry.closed == ['surface', 'llm']
        assert registry.registry_closed and mailbox.cleanup_confirmed
    asyncio.run(check())


def test_proactive_visual_cue_deadline_arms_before_any_provider_request():
    selected = proactive_command('turn', 1, [], reason='reflection', topic='Visual topic',
        cue='Fresh visual cue.', guidance={}, guidance_deadline=0)
    mailbox = StreamMailbox(selected)
    assert mailbox.guidance_consumed
    factories = []
    asyncio.run(stream_chat(selected, mailbox, lambda: factories.append('unexpected')))
    assert mailbox.drain().state == 'cancelled' and factories == []
    assert mailbox.cleanup_confirmed


def test_active_deadline_fences_queued_text_metadata_audio_and_playback_acknowledgment():
    async def check():
        mailbox = StreamMailbox(command(deadline=time.monotonic() + .05, voice=True))
        mailbox.bind()
        assert mailbox.consume_guidance()
        assert mailbox.publish('Previously queued text')
        assert mailbox.publish_metadata({'type': 'sentence', 'text': 'Previously queued speech'})
        selected_packet = packet()
        assert mailbox.publish_audio(selected_packet)
        update = mailbox.drain()
        assert update.audio == (selected_packet,)
        await asyncio.wait_for(mailbox.wait(), 1)
        assert mailbox.voice_cancellation.is_set()
        assert not mailbox.publish('Forbidden late reply')
        assert not mailbox.publish_metadata({'type': 'sentence', 'text': 'Forbidden late speech'})
        assert not mailbox.claim_audio(selected_packet)
        assert not mailbox.audio_result(selected_packet.request_id, True, 'played')
        assert not mailbox.playback_evidence
        mailbox.finish('completed')
        assert mailbox.drain().state == 'cancelled'
    asyncio.run(check())


def test_expiry_during_registry_cleanup_marks_playback_receipt_cancelled(tmp_path):
    async def check():
        class DelayedCleanup(VoiceRegistry):
            async def aclose(self):
                await self.requests[-1]['cancel_event'].wait()
                self.registry_closed = True
        registry = DelayedCleanup()
        registry.responses['surface'] = surface('think', '')
        registry.responses['llm'] = deep('Approved guided speech.')
        selected = command(deadline=time.monotonic() + .1, voice=True)
        mailbox = StreamMailbox(selected)
        paths = AppPaths(tmp_path)
        task = asyncio.create_task(stream_chat(selected, mailbox, lambda: registry, evidence_paths=paths))
        await ready(lambda: mailbox._audio is not None)
        update = mailbox.drain()
        audio = update.audio[0]
        assert mailbox.claim_audio(audio)
        assert mailbox.audio_result(audio.request_id, True, 'played')
        await asyncio.wait_for(task, 1)
        receipt = json.loads(paths.child('speech-playback.json').read_text())
        assert receipt['generationState'] == 'cancelled' and not receipt['played']
        assert not receipt['memoryExtracted'] and receipt['acknowledgments'] == []
        assert mailbox.drain().state == 'cancelled' and registry.registry_closed and mailbox.cleanup_confirmed
    asyncio.run(check())


def test_legacy_nonvisual_guidance_has_no_implicit_expiry_or_payload_change():
    selected = command()
    assert 'guidanceDeadline' not in selected.payload
    registry = Registry(surface('think', ''), deep('A normal guided answer.'))
    mailbox, update = run(selected, registry)
    assert update.state == 'completed' and mailbox.guidance_consumed and not mailbox.is_set()
    assert mailbox.guidance_deadline is None and registry.registry_closed
    assert 'Fresh visual hint.' in registry.requests[-1]['messages'][0]['content']


def test_direct_visual_commentary_cannot_accept_private_guidance_deadline_metadata():
    selected = Command('vision_commentary', 'turn', 1, {'text': 'Approved speech.', 'emotion': 'netral',
        'voice': True, 'guidanceDeadline': 100})
    with pytest.raises(ProviderError):
        command_messages(selected)


def test_source_retirement_before_delayed_deep_cannot_consume_still_unexpired_guide():
    async def check():
        entered, release = asyncio.Event(), asyncio.Event()
        async def held_surface(request):
            entered.set()
            await release.wait()
            yield {'type': 'text', 'delta': surface('say+think', 'A brief unrelated reaction.')}
            yield {'type': 'done'}
        registry = Registry(held_surface, RuntimeError('Retired guide entered deep'))
        selected = command(deadline=time.monotonic() + 60)
        mailbox = StreamMailbox(selected)
        task = asyncio.create_task(stream_chat(selected, mailbox, lambda: registry))
        await asyncio.wait_for(entered.wait(), 1)
        assert not mailbox.invalidate_guidance() and not mailbox.is_set()
        release.set()
        await asyncio.wait_for(task, 1)
        update = mailbox.drain()
        assert update.state == 'cancelled' and mailbox.is_set() and not mailbox.guidance_consumed
        assert [request['role'] for request in registry.requests] == ['surface']
        assert selected.payload['messages'][-1]['content'] == 'Original user question.'
        assert registry.registry_closed and mailbox.cleanup_confirmed
    asyncio.run(check())


def test_retired_dormant_guide_does_not_interrupt_surface_only_say():
    selected = command(deadline=time.monotonic() + 60)
    registry = Registry(surface('say', 'A greeting unrelated to vision.'), RuntimeError('Must not run'))
    mailbox = StreamMailbox(selected)
    assert not mailbox.invalidate_guidance() and not mailbox.is_set()
    asyncio.run(stream_chat(selected, mailbox, lambda: registry))
    assert mailbox.drain().state == 'completed' and not mailbox.guidance_consumed
    assert not mailbox.is_set() and registry.registry_closed and mailbox.cleanup_confirmed


def test_source_retirement_between_consumption_and_metadata_blocks_deep_publication():
    selected = command(deadline=time.monotonic() + 60)
    registry = Registry(surface('think', ''), RuntimeError('Retired guide entered deep'))
    mailbox = StreamMailbox(selected)
    publish_metadata = mailbox.publish_metadata
    def retire_before_metadata(event):
        if event['type'] == 'guidance_consumed':
            assert mailbox.invalidate_guidance()
        return publish_metadata(event)
    mailbox.publish_metadata = retire_before_metadata
    asyncio.run(stream_chat(selected, mailbox, lambda: registry))
    update = mailbox.drain()
    assert update.state == 'cancelled' and mailbox.guidance_consumed and mailbox.is_set()
    assert [request['role'] for request in registry.requests] == ['surface']
    assert not update.metadata and registry.registry_closed and mailbox.cleanup_confirmed


def test_retirement_before_consume_and_after_terminal_preserves_atomic_used_result():
    pending = StreamMailbox(command(deadline=time.monotonic() + 60))
    assert not pending.invalidate_guidance()
    assert not pending.consume_guidance() and not pending.guidance_consumed and pending.is_set()
    active = StreamMailbox(command())
    assert active.consume_guidance()
    active.finish('completed')
    assert active.drain().state == 'completed'
    assert active.invalidate_guidance() and active.is_set()
    assert not active.publish('Forbidden late guided reply')
