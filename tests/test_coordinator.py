"""Deterministic native stage routing, streaming, ownership and failure behavior."""

import asyncio
import json

import pytest

from amika.conversation.coordinator import (StageError, deep_guidance, generate_conversation)
from amika.conversation.reply_parser import utf16_length
from amika.providers import ProviderError


def surface(mode, text, status='ok'):
    return json.dumps({'status': status, 'mode': mode, 'segments': [{'text': text}] if text else []})


def deep(text, **extra):
    return json.dumps({'segments': [{'register': 'intimate', 'emotion': 'sayang',
        'speechEmotion': 'compassionate', 'text': text}], **extra})


class FixtureRegistry:
    def __init__(self, surface_reply=None, deep_reply=None, params=None):
        self.responses = {'surface': surface_reply, 'llm': deep_reply}
        self.requests, self.closed = [], []
        self.params = params or {}

    def get(self, role):
        if self.responses[role] is None:
            return None
        registry = self
        class Provider:
            async def stream(self, request):
                registry.requests.append({'role': role, **request})
                try:
                    response = registry.responses[role]
                    if isinstance(response, Exception):
                        raise response
                    if callable(response):
                        async for event in response(request):
                            yield event
                    else:
                        for chunk in response if isinstance(response, list) else [response]:
                            yield {'type': 'text', 'delta': chunk}
                        yield {'type': 'done'}
                finally:
                    registry.closed.append(role)
        return Provider()

    def status(self, role):
        return {'code': 'UNCONFIGURED'}

    def reply_options(self):
        return {'tts_available': True, 'tts_params': self.params}


async def collect_async(registry, **kwargs):
    return [event async for event in generate_conversation([], 'question', registry=registry,
        part_id_prefix='turn:', **kwargs)]


def collect(registry, **kwargs):
    return asyncio.run(collect_async(registry, **kwargs))


def sentences(events):
    return [event for event in events if event['type'] == 'sentence']


def parts(events):
    return [event for event in events if event['type'] == 'reply_part' and event['status'] == 'done']


def done(events):
    return next(event for event in events if event['type'] == 'conversation_done')


def test_reflexive_surface_uses_one_request_and_never_consumes_guidance():
    registry = FixtureRegistry(surface('say', 'Hei, muncul juga.'), RuntimeError('Must not call'))
    events = collect(registry, guidance=lambda: pytest.fail('Guidance consumed'))
    assert [request['role'] for request in registry.requests] == ['surface']
    assert registry.requests[0]['maxTokens'] == 256 and registry.closed == ['surface']
    assert done(events)['text'] == 'Hei, muncul juga.'
    assert [part['partId'] for part in parts(events)] == ['turn:surface']


@pytest.mark.parametrize('reaction, opening', [('Halo, sayang.', 'Halo juga, sayang.'),
    ('Ya gitu doang?', 'Ya gitu doang?'), ('Aku dengar.', 'AKU DENGAR! Aku dengar.')])
def test_stages_keep_original_user_and_remove_repeated_openings(reaction, opening):
    registry = FixtureRegistry(surface('say+think', reaction), deep(opening + ' Aku tetap dengerin kamu.'))
    events = collect(registry, guidance=lambda: {'hint': 'Lower the pressure.'})
    assert [request['role'] for request in registry.requests] == ['surface', 'llm']
    request = registry.requests[1]['messages']
    assert [message['role'] for message in request] == ['system', 'user']
    assert request[-1]['content'] == 'question' and reaction in request[0]['content']
    assert 'Lower the pressure.' in request[0]['content']
    assert [part['text'] for part in parts(events)] == [reaction, 'Aku tetap dengerin kamu.']
    assert done(events)['text'] == reaction + ' Aku tetap dengerin kamu.'
    assert ''.join(event['text'] for event in events if event['type'] == 'delta') == done(events)['text']
    assert [event['register'] for event in sentences(events)] == ['casual', 'intimate']
    assert len({event['segmentId'] for event in sentences(events)}) == 2


def test_every_split_preserves_deep_continuation_and_tone():
    raw = deep('Aku dengar. Aku tetap dengerin kamu.')
    for split in range(len(raw) + 1):
        events = collect(FixtureRegistry(surface('say+think', 'Aku dengar.'), [raw[:split], raw[split:]]))
        event = sentences(events)[1]
        assert event['text'] == 'Aku tetap dengerin kamu.' and event['speechEmotion'] == 'compassionate'
        with pytest.raises(TypeError):
            event['emotion'] = 'marah'


def test_fully_repeated_deep_output_finishes_surface_and_keeps_private_reflection():
    events = collect(FixtureRegistry(surface('say+think', 'Aku dengar.'), deep('Aku dengar.',
        reflectionRequest='Helpful follow-up.')))
    assert done(events)['text'] == 'Aku dengar.' and done(events)['reflectionRequest'] == 'Helpful follow-up.'
    assert [part['stage'] for part in parts(events)] == ['surface']
    assert not any(event['type'] == 'stage_error' for event in events)


@pytest.mark.parametrize('mode, status, expected', [('think', 'ok', ['llm']),
    ('say', 'ok', ['llm']), ('say', 'unfinished', []), ('say', 'not-for-me', [])])
def test_empty_surface_routes_once_or_finishes_silently(mode, status, expected):
    registry = FixtureRegistry(surface(mode, '', status), deep('Aku langsung jawab.'))
    events = collect(registry)
    assert [request['role'] for request in registry.requests][1:] == expected
    assert done(events).get('silent', False) == (not expected)


@pytest.mark.parametrize('early', [True, False])
def test_surface_overproduction_is_limited_even_with_zero_pause_merging(early):
    params = {'expression': {'sentencePauseMs': 0, 'earlyFirstSentence': early,
        'mergeShortSentences': {'minChars': 100, 'maxChars': 180}}}
    events = collect(FixtureRegistry(surface('say+think', 'Oh, begitu. Too much.'), deep('Aku lanjutkan.'), params))
    assert parts(events)[0]['text'] == 'Oh, begitu.'
    assert sentences(events)[0]['text'] == 'Oh, begitu.' and 'Too much' not in done(events)['text']


@pytest.mark.parametrize('response', [RuntimeError('private vendor'), 'ordinary text with no protocol',
    surface('invented', 'Should not leak.')])
def test_invalid_surface_never_leaks_text_and_uses_main_once(response):
    registry = FixtureRegistry(response, deep('Jawaban lengkap.'))
    events = collect(registry)
    assert [request['role'] for request in registry.requests] == ['surface', 'llm']
    assert done(events)['text'] == 'Jawaban lengkap.'
    assert all(part['stage'] == 'deep' for part in parts(events))
    assert 'private vendor' not in repr(events)


def test_unavailable_optional_surface_calls_required_main_once():
    registry = FixtureRegistry(None, deep('Aku langsung jawab.'))
    assert done(collect(registry))['text'] == 'Aku langsung jawab.'
    assert [request['role'] for request in registry.requests] == ['llm']


def test_partial_surface_failure_remains_actual_deep_context_and_reports_partial_part():
    async def response(request):
        yield {'type': 'text', 'delta': '{"mode":"say+think","segments":[{"text":"Aku dengar. '}
        raise ProviderError('NETWORK')
    registry = FixtureRegistry(response, deep('Kita lanjutkan.'))
    events = collect(registry)
    assert parts(events)[0]['partial'] and parts(events)[0]['text'] == 'Aku dengar.'
    assert 'Aku dengar.' in registry.requests[1]['messages'][0]['content']
    assert done(events)['text'] == 'Aku dengar. Kita lanjutkan.'


def test_deep_failure_keeps_surface_without_retry_and_empty_deep_failure_rejects():
    registry = FixtureRegistry(surface('say+think', 'Aku dengar.'), RuntimeError('private deep'))
    events = collect(registry)
    assert done(events)['text'] == 'Aku dengar.'
    assert next(event for event in events if event['type'] == 'stage_error')['stage'] == 'deep'
    assert 'private deep' not in repr(events) and len(registry.requests) == 2
    with pytest.raises(StageError):
        collect(FixtureRegistry(surface('think', ''), ProviderError('TIMEOUT')))


def test_stage_transition_uses_only_excess_pause_and_opening_removal_precedes_merging():
    events = collect(FixtureRegistry(surface('say+think', 'Aku dengar.'), deep('Aku dengar. Aku lanjutkan.'),
        {'expression': {'sentencePauseMs': 200, 'segmentPauseMs': 350}}))
    assert [(event['pauseBeforeMs'], event['pauseAfterMs']) for event in sentences(events)] == [(0, 200), (150, 200)]
    events = collect(FixtureRegistry(surface('say+think', 'Aku dengar.'), deep('Aku dengar. Coba cerita. Aku siap.'),
        {'expression': {'sentencePauseMs': 0}}))
    assert sentences(events)[1]['text'] == 'Coba cerita.'


def test_early_surface_sentence_before_provider_completion_and_cancelled_deep_has_no_done():
    async def check():
        released, cancelled = asyncio.Event(), asyncio.Event()
        async def response(request):
            yield {'type': 'text', 'delta': '{"mode":"say+think","segments":[{"text":"Aku dengar. '}
            await released.wait()
            yield {'type': 'text', 'delta': '"}]}'}
            yield {'type': 'done'}
        async def main(request):
            await cancelled.wait()
            yield {'type': 'text', 'delta': deep('Obsolete.')}
        registry = FixtureRegistry(response, main)
        stream = generate_conversation([], 'question', registry=registry, cancel_event=cancelled)
        while (event := await anext(stream))['type'] != 'sentence':
            pass
        assert event['text'] == 'Aku dengar.' and len(registry.requests) == 1
        released.set()
        while (event := await anext(stream))['type'] != 'reply_part' or event['status'] != 'done':
            pass
        task = asyncio.create_task(anext(stream))
        await asyncio.sleep(0)
        cancelled.set()
        with pytest.raises(ProviderError) as caught:
            await task
        assert caught.value.code == 'ABORTED' and registry.closed == ['surface', 'llm']
        await stream.aclose()
    asyncio.run(check())


def test_private_guidance_is_bounded_and_no_user_is_fabricated_when_skipping_surface():
    value = deep_guidance({'hint': '👩' * 900, 'plan': ['👩' * 200] * 10, 'extra': 'ignored'})
    assert utf16_length(value['hint']) == 1600 and len(value['plan']) == 8
    assert all(utf16_length(item) == 300 for item in value['plan'])
    async def check():
        registry = FixtureRegistry(RuntimeError('unused surface'), deep('Continue.'))
        events = [event async for event in generate_conversation([], None, registry=registry,
            skip_surface=True, internal_instruction='Shared story.', guidance={'hint': 'Helpful.'})]
        assert done(events)['text'] == 'Continue.'
        assert [message['role'] for message in registry.requests[0]['messages']] == ['system']
    asyncio.run(check())


def test_closing_consumer_retires_all_nested_provider_streams_before_new_work():
    async def check():
        registry = FixtureRegistry(surface('say+think', 'Aku dengar.'), deep('Never called.'))
        stream = generate_conversation([], 'question', registry=registry)
        while (await anext(stream))['type'] != 'reply_part':
            pass
        assert not registry.closed
        await stream.aclose()
        assert registry.closed == ['surface'] and len(registry.requests) == 1
    asyncio.run(check())
