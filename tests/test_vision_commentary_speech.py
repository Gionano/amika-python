"""Approved visual speech uses TTS/playback fixtures, never another AI reply."""

import asyncio
from dataclasses import replace

import pytest

from amika.conversation.proactive import ProactiveConversation
from amika.conversation.text_chat import (
    StreamMailbox, TextChatService, command_messages, vision_commentary_command,
)
from amika.core.messages import Command
from amika.providers import ProviderError
from test_speech import Voice, ready


class Registry:
    def __init__(self, voice=None, *, configured=True):
        self.voice = voice or Voice()
        self.configured = configured
        self.roles, self.closed = [], False

    def get(self, role):
        self.roles.append(role)
        assert role == 'tts', 'Approved commentary contacted a second AI stage.'
        return self.voice if self.configured else None

    def reply_options(self):
        return {'tts_available': self.get('tts') is not None,
            'tts_params': {'expression': {'sentencePauseMs': 250, 'selection': 'native'}}}

    async def aclose(self):
        self.closed = True


async def run(registry, *, text='First approved sentence. Second approved sentence.', played=True, muted=False):
    command = vision_commentary_command('visual-turn', 1, text,
        emotion='penasaran', speech_emotion='curious')
    mailbox = StreamMailbox(command)
    if muted:
        mailbox.mute_voice()
    service = TextChatService(lambda: registry)
    service.mailbox = mailbox
    task = asyncio.create_task(service.handle(command))
    updates, packets = [], []
    async def consume():
        while not task.done():
            update = mailbox.drain()
            if update is not None:
                updates.append(update)
                for packet in update.audio:
                    packets.append(packet)
                    assert mailbox.claim_audio(packet)
                    assert mailbox.audio_result(packet.request_id, played,
                        'played' if played else 'device_failed')
            await asyncio.sleep(.001)
        await task
        if (update := mailbox.drain()) is not None:
            updates.append(update)
    await asyncio.wait_for(consume(), 3)
    return service, mailbox, updates, packets


def metadata(updates):
    return [event for update in updates for event in update.metadata]


def test_approved_text_is_spoken_directly_with_sentence_tone_and_pause_ownership():
    registry = Registry()
    service, mailbox, updates, packets = asyncio.run(run(registry))
    assert updates[-1].state == 'completed' and mailbox.cleanup_confirmed
    assert service.vision_router is None and mailbox.vision_exchange is None
    assert registry.closed and registry.voice.closed == 2
    assert set(registry.roles) == {'tts'}
    assert [request['text'] for request in registry.voice.requests] == [
        'First approved sentence.', 'Second approved sentence.']
    assert [request['sentenceIndex'] for request in registry.voice.requests] == [0, 1]
    assert all(request['emotion'] == 'penasaran' and request['speechEmotion'] == 'curious'
        for request in registry.voice.requests)
    assert [packet.request_id for packet in packets] == [1, 2]
    assert len({packet.segment_id for packet in packets}) == 2
    assert all(packet.speech_id == 'visual-turn:speech' and packet.pause_after_ms == 250
        and packet.cue['stage'] == 'vision' and packet.cue['register'] == 'casual' for packet in packets)
    events = metadata(updates)
    done = next(event for event in events if event['type'] == 'conversation_done')
    assert done['text'] == 'First approved sentence. Second approved sentence.'
    assert done['origin'] == 'vision' and 'reflectionRequest' not in done
    assert events[-1]['type'] == 'speech_done' and events[-1]['played']
    assert sum(event['type'] == 'sentence' for event in events) == 2
    assert not any(event['type'] == 'guidance_consumed' for event in events)


def test_command_contains_no_synthetic_user_history_or_private_guidance():
    command = vision_commentary_command('visual-turn', 1, 'Approved text.')
    assert command.operation == 'vision_commentary' and command_messages(command) == []
    assert set(command.payload) == {'text', 'emotion', 'voice'}
    for field in ('messages', 'guidance', 'vision', 'reflectionRequest', 'provider'):
        invalid = Command(command.operation, command.command_id, command.generation,
            {**command.payload, field: 'private fixture'})
        with pytest.raises(ProviderError):
            command_messages(invalid)


@pytest.mark.parametrize('text', ['', ' ', 'x' * 1001, 'a' + '\U0001f600' * 500,
    'private\0text', 'private\x01text', '\ud800', '[laughs]'])
def test_commentary_rejects_unbounded_invalid_or_unspoken_text(text):
    with pytest.raises(ProviderError):
        vision_commentary_command('visual-turn', 1, text)


@pytest.mark.parametrize('field,value', [('command_id', '\ud800'), ('command_id', ''),
    ('generation', True), ('generation', 0)])
def test_direct_command_rejects_invalid_ownership_before_provider_work(field, value):
    command = vision_commentary_command('visual-turn', 1, 'Approved text.')
    with pytest.raises(ProviderError):
        command_messages(replace(command, **{field: value}))


@pytest.mark.parametrize('emotion,speech', [('invented', None), ('netral', 'invented'), ([], None)])
def test_direct_command_rejects_unsupported_tone_metadata(emotion, speech):
    with pytest.raises(ProviderError):
        vision_commentary_command('visual-turn', 1, 'Approved text.', emotion, speech)


def test_unconfigured_voice_never_publishes_commentary_as_a_completed_reply():
    registry = Registry(configured=False)
    _, mailbox, updates, packets = asyncio.run(run(registry))
    assert updates[-1].state == 'failed' and updates[-1].code == 'UNSUPPORTED'
    assert not packets and not registry.voice.requests and registry.closed and mailbox.cleanup_confirmed
    assert not any(event['type'] == 'conversation_done' for event in metadata(updates))


def test_mute_and_failed_device_acknowledgment_never_fabricate_played_evidence():
    for muted in (False, True):
        registry = Registry()
        _, mailbox, updates, _ = asyncio.run(run(registry, played=False, muted=muted))
        assert not metadata(updates)[-1]['played'] and not mailbox.playback_evidence
        if muted:
            assert registry.voice.requests == []
        assert registry.closed and mailbox.cleanup_confirmed


def test_cancellation_retires_tts_iterator_and_no_completed_speech_is_admitted():
    class HeldVoice(Voice):
        async def stream(self, request):
            self.requests.append(request)
            try:
                while not request['cancel_event'].is_set():
                    await asyncio.sleep(.001)
                if False:
                    yield None
            finally:
                self.closed += 1
    async def check():
        registry = Registry(HeldVoice())
        command = vision_commentary_command('visual-turn', 1, 'Approved text.')
        mailbox = StreamMailbox(command)
        service = TextChatService(lambda: registry)
        service.mailbox = mailbox
        task = asyncio.create_task(service.handle(command))
        await ready(lambda: bool(registry.voice.requests))
        mailbox.cancel()
        await asyncio.wait_for(task, 1)
        assert mailbox.drain().state == 'cancelled'
        assert registry.closed and registry.voice.closed == 1 and mailbox.cleanup_confirmed
        assert not mailbox.playback_evidence
    asyncio.run(check())


def test_failed_tts_cleanup_retains_actual_iterator_and_blocks_completion():
    from test_speech import wav
    class BrokenStream:
        def __init__(self):
            self.sent = False
        def __aiter__(self):
            return self
        async def __anext__(self):
            if self.sent:
                raise StopAsyncIteration
            self.sent = True
            return {'type': 'audio', 'format': 'wav', 'data': wav()}
        async def aclose(self):
            raise RuntimeError('Private fixture vendor cleanup')
    owner = BrokenStream()
    class BrokenVoice(Voice):
        def stream(self, request):
            self.requests.append(request)
            return owner
    registry = Registry(BrokenVoice())
    _, mailbox, updates, packets = asyncio.run(run(registry, text='Approved text.'))
    assert updates[-1].state == 'failed' and updates[-1].code == 'CLEANUP'
    assert mailbox.retained_owners == [owner] and not mailbox.cleanup_confirmed
    assert not packets and registry.closed and not mailbox.playback_evidence


def visual_policy():
    policy = ProactiveConversation(enabled=False)
    policy.register('chat', 0, audio_ready=False)
    policy.user_activity('chat', 1)
    return policy


def start(policy, index=1, now=2):
    return policy.start_vision('chat', now, f'vision-{index}', f'vision-{index}:speech', tts_available=True)


def complete(policy, attempt, now=3, *, played=True, has_audio=True):
    result = policy.playback_completed('chat', now, f'vision-{attempt.attempt_id}',
        f'vision-{attempt.attempt_id}:speech', origin='vision', played=played, has_audio=has_audio,
        sequence=attempt.sequence)
    assert policy.finish_generation(attempt)
    return result


def test_visual_admission_is_independent_of_proactive_checkbox_and_optional_llm_slots():
    policy = visual_policy()
    assert not policy.enabled and not policy.sessions['chat'].audio_ready
    assert policy.can_start_vision('chat', 2, True)
    attempt = start(policy)
    assert attempt.reason == 'vision' and policy.current(attempt)
    policy.set_enabled(False, 2.1)
    policy.set_ready('chat', False, 2.2)
    assert policy.current(attempt)
    assert complete(policy, attempt)
    assert policy.active_attempt is None and policy.begin(100) is None
    assert policy.sessions['chat'].unanswered == 1


@pytest.mark.parametrize('block', ['tts', 'voice', 'busy', 'typing', 'other', 'active'])
def test_visual_admission_requires_explicit_voice_and_exclusive_latest_conversation(block):
    policy = visual_policy()
    options = {'tts_available': True, 'voice_ready': True}
    if block == 'tts':
        options['tts_available'] = False
    elif block == 'voice':
        options['voice_ready'] = False
    elif block == 'busy':
        policy.update_session('chat', busy=True)
    elif block == 'typing':
        policy.user_activity('chat', 2, active=True)
    elif block == 'other':
        policy.register('other', 2)
        policy.user_activity('other', 2)
    else:
        assert start(policy) is not None
    assert not policy.can_start_vision('chat', 3, **options)
    assert policy.start_vision('chat', 3, 'blocked', 'blocked:speech', **options) is None


def test_visual_playback_counts_only_success_and_never_creates_reflection_evidence():
    policy = visual_policy()
    for index, played in enumerate((False, True, True), start=1):
        attempt = start(policy, index, now=index * 2)
        assert attempt is not None
        assert complete(policy, attempt, now=index * 2 + 1, played=played)
        assert not policy.playback_completed('chat', index * 2 + 1, f'vision-{index}',
            f'vision-{index}:speech', origin='vision', played=True, has_audio=True)
    state = policy.sessions['chat']
    assert state.unanswered == 2 and state.completed == {} and state.pending is None
    assert not policy.can_start_vision('chat', 20, True)
    policy.set_enabled(True, 20)
    policy.set_ready('chat', True, 20)
    assert not policy.request_reflection('chat', 'Invent a user fact', 'vision-3', 'vision-3:speech')
    assert policy.begin(100) is None


def test_visual_and_ordinary_proactive_speech_share_one_played_unanswered_limit():
    policy = visual_policy()
    attempt = start(policy)
    assert complete(policy, attempt)
    policy.set_enabled(True, 4)
    policy.set_ready('chat', True, 4)
    policy.update_session('chat', available={'reflection': True, 'llm': True, 'tts': True})
    assert not policy.request_reflection('chat', 'Invent a visual fact', 'vision-1', 'vision-1:speech')
    ordinary = policy.begin(34)
    assert ordinary is not None
    assert policy.apply_decision(ordinary, {'action': 'SPEAK', 'topic': 'New topic', 'cue': 'New thought'}, 34) == 'SPEAK'
    assert policy.attach_speech(ordinary, 'ordinary-turn', 'ordinary-speech')
    assert policy.playback_completed('chat', 35, 'ordinary-turn', 'ordinary-speech',
        origin='proactive', played=True, has_audio=True, sequence=ordinary.sequence)
    assert policy.finish_generation(ordinary)
    assert policy.sessions['chat'].unanswered == 2
    assert policy.begin(100) is None and not policy.can_start_vision('chat', 100, True)


def test_user_activity_cancels_visual_ownership_and_late_receipt_cannot_rearm_it():
    policy = visual_policy()
    attempt = start(policy)
    policy.user_activity('chat', 3, active=True)
    assert not policy.current(attempt)
    assert not policy.playback_completed('chat', 4, 'vision-1', 'vision-1:speech', origin='vision',
        played=True, has_audio=True, sequence=attempt.sequence)
    assert policy.sessions['chat'].unanswered == 0 and policy.sessions['chat'].vision_completed == {}


def test_visual_guidance_retraction_does_not_change_user_activity_or_playback_count():
    policy = visual_policy()
    state = policy.sessions['chat']
    state.hint, state.plan, state.unanswered = 'Retired visual hint', ('Retired plan',), 1
    before = state.sequence, state.last_activity
    assert policy.clear_guidance('chat')
    assert policy.guidance('chat') == {'hint': '', 'plan': ()}
    assert (state.sequence, state.last_activity) == before and state.unanswered == 1
    assert not policy.clear_guidance('unknown')
