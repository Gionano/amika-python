"""Actual staged request payloads preserve visual context and existing speech."""

import asyncio
from copy import deepcopy
import json

import pytest

from amika.conversation.coordinator import generate_conversation, stage_events
from amika.conversation.prompts import WAIFU_SYSTEM_PROMPT, reply_messages
from amika.providers import ProviderError
from test_coordinator import FixtureRegistry, collect, deep, done, parts, surface
from test_visual_context import context


def test_both_native_stages_receive_same_fresh_inspection_without_user_history_mutation():
    history = [{'role': 'user', 'content': 'Earlier question.'},
               {'role': 'assistant', 'content': 'Earlier answer.'}]
    captured = deepcopy(history)
    vision = context(description='A visible error dialog.')
    registry = FixtureRegistry(surface('say+think', 'Aku lihat dulu.'), deep('Ada pesan galat.'))
    async def run():
        return [event async for event in generate_conversation(history, 'Look at the screen error.',
            registry=registry, vision=vision, guidance={'hint': 'Be concise.'}, strict_cleanup=True)]
    events = asyncio.run(run())
    assert history == captured and [request['role'] for request in registry.requests] == ['surface', 'llm']
    for request in registry.requests:
        messages = request['messages']
        assert messages[1:-1] == history and messages[-1]['content'] == 'Look at the screen error.'
        assert '"requested":true' in messages[0]['content'] and 'A visible error dialog.' in messages[0]['content']
        assert 'explicit-source-1' not in messages[0]['content']
        assert request['_nativeCleanup'] is True
        assert all(type(message['content']) is str for message in messages)
    assert 'Be concise.' in registry.requests[1]['messages'][0]['content']
    assert [value['text'] for value in parts(events)] == ['Aku lihat dulu.', 'Ada pesan galat.']
    assert 'A visible error dialog.' not in repr(events) and done(events)['text'] == 'Aku lihat dulu. Ada pesan galat.'


@pytest.mark.parametrize('status', ['off', 'failed', 'retired'])
def test_both_stages_receive_named_source_failure_without_another_source_or_cached_view(status):
    registry = FixtureRegistry(surface('say+think', 'Aku belum bisa lihat.'), deep('Coba lewat monitor penglihatan.'))
    events = collect(registry, vision=context(status, description=None))
    assert done(events)['text']
    for request in registry.requests:
        prompt = request['messages'][0]['content']
        assert f'"source":"screen","status":"{status}"' in prompt
        assert '"source":"webcam"' not in prompt and 'A visible editor window.' not in prompt
        assert 'answer only from the selected sources with status fresh' in prompt


def test_none_visual_context_keeps_staged_request_contents_identical():
    first = FixtureRegistry(surface('say+think', 'Aku dengar.'), deep('Kita lanjutkan.'))
    second = FixtureRegistry(surface('say+think', 'Aku dengar.'), deep('Kita lanjutkan.'))
    assert [dict(event) for event in collect(first)] == [dict(event) for event in collect(second, vision=None)]
    def request_json(request):
        return json.dumps({key: value for key, value in request.items() if key != 'cancel_event'}, sort_keys=True)
    assert [request_json(request) for request in first.requests] == [request_json(request) for request in second.requests]


def test_passive_visual_context_adds_no_new_user_turn_and_is_relevance_bound():
    history = [{'role': 'user', 'content': 'We are discussing anime.'}]
    result = reply_messages(history, 'What do you think?', vision=context('recent', requested=False))
    assert result[1:] == [*history, {'role': 'user', 'content': 'What do you think?'}]
    assert result[0]['content'].startswith(WAIFU_SYSTEM_PROMPT)
    assert '"requested":false' in result[0]['content']
    assert 'previous scene, never its current condition' in result[0]['content']
    assert 'Never redirect unrelated conversation' in result[0]['content']


def test_malformed_visual_context_rejects_before_any_stage_provider_discovery():
    class NeverRegistry:
        def get(self, role):
            pytest.fail('Provider discovery occurred before context admission.')

        def reply_options(self):
            pytest.fail('Voice discovery occurred before context admission.')
    malformed = context('failed', description='Cached view must not reach provider.')
    async def run():
        return [event async for event in generate_conversation([], 'Look at screen.',
            registry=NeverRegistry(), vision=malformed)]
    with pytest.raises(ProviderError) as caught:
        asyncio.run(run())
    assert caught.value.code == 'BAD_REQUEST'
    async def direct():
        return [event async for event in stage_events(NeverRegistry(), [], 'Look.', None, {},
                                                     role='llm', vision=malformed)]
    with pytest.raises(ProviderError):
        asyncio.run(direct())


def test_visual_context_is_snapshotted_before_surface_provider_can_mutate_original():
    vision = context(description='The admitted scene.')
    async def mutate(request):
        vision['sources'][0]['description'] = 'Later unrelated scene.'
        yield {'type': 'text', 'delta': surface('say+think', 'Aku lihat.')}
        yield {'type': 'done'}
    registry = FixtureRegistry(mutate, deep('Aku lanjutkan.'))
    collect(registry, vision=vision)
    assert all('The admitted scene.' in request['messages'][0]['content'] for request in registry.requests)
    assert all('Later unrelated scene.' not in request['messages'][0]['content'] for request in registry.requests)
