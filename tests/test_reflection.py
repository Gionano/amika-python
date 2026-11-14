"""Private reflection protocol and deterministic owned-provider decisions."""

import asyncio
from dataclasses import replace
import json

import httpx
import pytest

from amika.conversation import reflection
from amika.conversation.reflection import (DECISION_PROMPT, QUIET_QUESTION_RULE,
    REFLECTION_FOLLOWUP_RULE, SETTLED_TOPIC_RULE, ReflectionResult, decide, decision_prompt,
    history_snapshot, parse_decision, proactive_speech_instruction, repeats_topic)
from amika.conversation.reply_parser import utf16_length
from amika.core.messages import Command
from amika.providers import ProviderError, ProviderRegistry
from amika.providers.errors import ProviderCleanupError
from test_providers import Chunks, config, sse_response


def command(**updates):
    payload = {'reason': 'idle', 'request': '',
        'history': [{'role': 'user', 'content': 'Original question.'},
            {'role': 'assistant', 'content': 'Delivered reply.'}],
        'vision': '', 'topics': ['Earlier topic'], 'guidance': {'hint': '', 'plan': []},
        'quietSeconds': 30}
    payload.update(updates)
    return Command('reflection', 'decision-1', 4, payload)


class Provider:
    def __init__(self, text='{"action":"SKIP"}', *, events=None, failure=None):
        self.text, self.events, self.failure = text, events, failure
        self.requests, self.closed = [], False

    async def stream(self, request):
        self.requests.append(request)
        try:
            for event in self.events if self.events is not None else [
                    {'type': 'text', 'delta': self.text}, {'type': 'done'}]:
                yield event
            if self.failure is not None:
                raise self.failure
        finally:
            self.closed = True


class Registry:
    def __init__(self, provider=None, *, missing=(), cleanup_error=False):
        self.provider = provider or Provider()
        self.missing = missing
        self.cleanup_error = cleanup_error
        self.slots, self.closed = [], False

    def get(self, slot):
        self.slots.append(slot)
        return None if slot in self.missing else self.provider

    async def aclose(self):
        self.closed = True
        if self.cleanup_error:
            raise RuntimeError('private-provider private-key')


def run(registry=None, selected=None):
    registry = registry or Registry()
    return asyncio.run(decide(selected or command(), lambda: registry))


def test_idle_and_requested_prompts_keep_the_reference_private_rules():
    assert decision_prompt('idle').startswith(DECISION_PROMPT)
    assert SETTLED_TOPIC_RULE in decision_prompt('idle')
    assert QUIET_QUESTION_RULE in decision_prompt('idle')
    assert REFLECTION_FOLLOWUP_RULE not in decision_prompt('idle')
    assert REFLECTION_FOLLOWUP_RULE in decision_prompt('reflection')
    assert 'return SKIP or GUIDE without initiating speech' in decision_prompt('reflection')
    assert 'If no suitable fresh question is available, return SKIP.' in decision_prompt('idle')


def test_proactive_speech_cue_is_context_without_a_fabricated_user_message():
    topic, cue = 'Topik "baru"', 'Tanyakan preferensinya.'
    instruction = proactive_speech_instruction('idle', topic, cue)
    assert instruction.startswith(QUIET_QUESTION_RULE)
    encoded = instruction.split('Private topic and cue (context only): ', 1)[1].splitlines()[0]
    assert json.loads(encoded) == {'topic': topic, 'cue': cue}
    assert 'assume a user reply' in instruction and 'invent completed real-world actions' in instruction
    assert proactive_speech_instruction('reflection').startswith(REFLECTION_FOLLOWUP_RULE)


@pytest.mark.parametrize('value', ['', '?!', None, '   '])
def test_blank_topics_always_repeat(value):
    assert repeats_topic(value, [])


@pytest.mark.parametrize('topic, previous', [('Ｃｏｄｅ　Ｂａｎｋ', 'code bank!'),
    ('Resep makan malam baru', 'resep makan malam'), ('漢字 ＡＢＣ', '漢字 abc'),
    ('empat tiga dua satu', 'satu dua tiga empat'), ('音楽 １２３', '音楽 123')])
def test_topic_equivalence_and_jaccard_boundary(topic, previous):
    assert repeats_topic(topic, [previous])
    assert not repeats_topic(topic, ['distinct useful angle'])


def test_topic_overlap_below_boundary_is_a_new_angle():
    assert not repeats_topic('one two three four five', ['one two three'])
    assert not repeats_topic('new cooking preference', ['', 'past music preference'])


def test_history_snapshot_preserves_recent_text_and_excludes_images():
    values = [{'role': 'user', 'content': f'Question {index}'} for index in range(14)]
    values.append({'role': 'assistant', 'content': [{'type': 'text', 'text': 'Actual reply'},
        {'type': 'image', 'base64': 'private-image'}, {'type': 'text', 'text': 'New detail'}]})
    snapshot = history_snapshot(values)
    assert len(snapshot) == 12 and snapshot[0]['content'] == 'Question 3'
    assert snapshot[-1]['content'] == 'Actual reply\nNew detail'
    assert 'private-image' not in repr(snapshot)
    with pytest.raises(TypeError):
        snapshot[-1]['content'] = 'changed'
    values[-1]['content'][0]['text'] = 'mutated'
    assert snapshot[-1]['content'] == 'Actual reply\nNew detail'
    assert history_snapshot(None) == ()


def test_parser_preserves_plan_omission_clear_and_private_bounds():
    omitted = parse_decision({'text': '{"action":"guide","hint":"  Softer pressure.  "}'})
    assert omitted['action'] == 'GUIDE' and omitted['hint'] == 'Softer pressure.' and omitted['plan'] is None
    cleared = parse_decision({'text': '{"action":"GUIDE","plan":[]}'})
    assert cleared['plan'] == ()
    value = parse_decision({'text': json.dumps({'action': 'SPEAK', 'hint': '😊' * 600,
        'plan': ['x' * 300] * 10, 'cue': '💬' * 800}, ensure_ascii=False)})
    assert utf16_length(value['hint']) == 800
    assert len(value['plan']) == 8 and len(value['plan'][0]) == 200
    assert utf16_length(value['cue']) == 1200 and utf16_length(value['topic']) == 200
    with pytest.raises(TypeError):
        value['hint'] = 'changed'


@pytest.mark.parametrize('text', ['```json\n{"action":"GUIDE","plan":["Wait."]}\n```',
    '```JSON {"action":"GUIDE","plan":["Wait."]} ```', '{"action":"GUIDE","plan":["Wait."]}'])
def test_json_fences_and_safe_private_plan(text):
    assert parse_decision({'text': text})['plan'] == ('Wait.',)


def test_old_topic_only_and_missing_or_nonstring_action_remain_compatible():
    assert parse_decision({'text': '{"action":"SPEAK","topic":"Topic"}'})['cue'] == 'Topic'
    assert parse_decision({'text': '{"hint":"Direction"}'})['action'] == 'SKIP'
    assert parse_decision({'text': '{"action":false}'})['action'] == 'SKIP'
    value = parse_decision({'text': '{"action":"GUIDE","plan":["  ",1," Keep space. ",null]}'})
    assert value['plan'] == ('Keep space.',)


@pytest.mark.parametrize('text', ['[]', 'null', '"private-key"', 'not JSON private-key',
    '{"action":"GUIDE","hint":"\\ud800"}', '{"action":"GUIDE","hint":"\\u0000"}',
    '{"action":"GUIDE","unused":NaN}', '[' * 1000, '{"action":"GUIDE","hint":"' + 'x' * 16000 + '"}'])
def test_invalid_decisions_use_only_safe_errors(text):
    with pytest.raises(ProviderError) as caught:
        parse_decision({'text': text})
    assert caught.value.code == 'BAD_RESPONSE' and 'private-key' not in str(caught.value)


def test_worker_calls_only_saved_reflection_and_keeps_context_as_data():
    provider = Provider('{"action":"GUIDE","hint":"Private direction.","plan":[]}')
    registry = Registry(provider)
    selected = command(reason='reflection', request='Help finish the thought.', vision='Explicit valid fixture description.')
    result = run(registry, selected)
    assert result.state == 'completed' and result.code is None
    assert registry.slots == ['reflection', 'llm', 'tts'] and registry.closed and provider.closed
    request = provider.requests[0]
    assert request['maxTokens'] == 500 and request['temperature'] == .3 and request['json'] is True
    assert request['_nativeCleanup'] is True and request['timeouts']['totalMs'] == 30000
    assert request['messages'][0]['content'] == decision_prompt('reflection')
    context = json.loads(request['messages'][1]['content'])
    assert context == {'conversation': [{'role': 'user', 'content': 'Original question.'},
        {'role': 'assistant', 'content': 'Delivered reply.'}], 'visionContext': 'Explicit valid fixture description.',
        'previousTopics': ['Earlier topic'], 'guidance': {'hint': '', 'plan': []},
        'trigger': 'reflection', 'request': 'Help finish the thought.', 'quietForSeconds': 30}
    assert result.decision['hint'] == 'Private direction.' and result.decision['plan'] == ()
    assert 'Private direction' not in repr(result) and 'Original question' not in repr(result)


@pytest.mark.parametrize('missing', ['reflection', 'llm', 'tts'])
def test_unavailable_required_slot_does_not_start_decision_or_fallback(missing):
    registry = Registry(missing=(missing,))
    result = run(registry)
    assert result.state == 'unavailable' and result.code == 'UNCONFIGURED'
    assert result.available[missing] is False and registry.provider.requests == [] and registry.closed


@pytest.mark.parametrize('changes', [{'quietSeconds': float('nan')}, {'quietSeconds': True},
    {'quietSeconds': -1}, {'quietSeconds': 10**1000}, {'reason': 'invalid'}, {'request': 1},
    {'vision': None}, {'topics': ['x'] * 9}, {'topics': [1]}, {'guidance': {'plan': 'wrong'}},
    {'guidance': {'analysis': 'private'}}, {'history': [{'role': 'tool', 'content': 'invalid'}]},
    {'request': '\ud800'}, {'vision': '\0'}, {'guidance': {'hint': '\ud800'}}])
def test_invalid_commands_do_not_open_registry(changes):
    calls = []
    result = asyncio.run(decide(command(**changes), lambda: calls.append('unexpected')))
    assert result.state == 'failed' and result.code == 'BAD_REQUEST' and calls == []


@pytest.mark.parametrize('events', [[{'type': 'text', 'delta': '{}'}],
    [{'type': 'audio', 'data': b'private'}], [{'type': 'text', 'delta': 1}],
    [{'type': 'done'}, {'type': 'text', 'delta': 'late'}],
    [{'type': 'text', 'delta': 'x' * 16001}], [{'type': 'text', 'delta': '\ud800'}]])
def test_stream_admission_requires_bounded_text_and_one_final_done(events):
    registry = Registry(Provider(events=events))
    result = run(registry)
    assert result.state == 'failed' and result.code == 'BAD_RESPONSE'
    assert registry.closed and registry.provider.closed and result.decision is None


def test_failed_iterator_close_is_retained_and_never_retried():
    class Iterator:
        def __init__(self):
            self.index, self.closes = 0, 0

        def __aiter__(self):
            return self

        async def __anext__(self):
            self.index += 1
            if self.index == 1:
                return {'type': 'text', 'delta': '{"action":"SKIP"}'}
            if self.index == 2:
                return {'type': 'done'}
            raise StopAsyncIteration

        async def aclose(self):
            self.closes += 1
            if self.closes == 1:
                raise RuntimeError('private-key')
    iterator = Iterator()
    provider = Provider()
    provider.stream = lambda request: iterator
    registry = Registry(provider)
    result = run(registry)
    assert result.code == 'CLEANUP' and result.state == 'failed' and result.decision is None
    assert result.retained_owners == (iterator,) and iterator.closes == 1 and registry.closed


def test_failed_registry_close_invalidates_decision_and_retains_owner():
    registry = Registry(cleanup_error=True)
    result = run(registry)
    assert result.code == 'CLEANUP' and result.decision is None
    assert result.retained_owners == (registry,) and 'private' not in repr(result)


def test_typed_nested_cleanup_preserves_actual_owner():
    owner = object()
    registry = Registry(Provider(failure=ProviderCleanupError(owner)))
    result = run(registry)
    assert result.code == 'CLEANUP' and result.retained_owners == (owner,)
    assert result.decision is None and registry.closed


def test_cancel_before_start_never_opens_registry():
    async def run():
        cancelled, calls = asyncio.Event(), []
        cancelled.set()
        result = await decide(command(), lambda: calls.append('unexpected'), cancelled)
        assert result.state == 'cancelled' and result.code == 'ABORTED' and calls == []
    asyncio.run(run())


@pytest.mark.parametrize('by_task', [False, True])
def test_cooperative_cancellation_waits_for_iterator_and_registry_cleanup(by_task):
    async def run():
        entered, exited, cancelled = asyncio.Event(), asyncio.Event(), asyncio.Event()
        class Waiting(Provider):
            async def stream(self, request):
                try:
                    entered.set()
                    await asyncio.Event().wait()
                    yield {'type': 'done'}
                finally:
                    exited.set()
        registry = Registry(Waiting())
        task = asyncio.create_task(decide(command(), lambda: registry, cancelled))
        await entered.wait()
        if by_task:
            task.cancel()
        else:
            cancelled.set()
        result = await task
        assert result.state == 'cancelled' and result.code == 'ABORTED'
        assert exited.is_set() and registry.closed and not result.retained_owners
    asyncio.run(run())


def test_decision_deadline_never_admits_late_output(monkeypatch):
    monkeypatch.setattr(reflection, 'DECISION_TIMEOUT_SECONDS', .02)
    async def run():
        exited = asyncio.Event()
        class Waiting(Provider):
            async def stream(self, request):
                try:
                    await asyncio.sleep(1)
                    yield {'type': 'text', 'delta': '{"action":"SPEAK","topic":"late"}'}
                    yield {'type': 'done'}
                finally:
                    exited.set()
        registry = Registry(Waiting())
        result = await decide(command(), lambda: registry)
        assert result.state == 'failed' and result.code == 'TIMEOUT' and result.decision is None
        assert exited.is_set() and registry.closed
    asyncio.run(run())


def test_real_openai_adapter_keeps_json_protocol_and_closes_http_fixture():
    async def run():
        requests, streams = [], []
        document = config(profile={'flags': {'supportsJsonMode': True}})
        document['profiles']['voice'] = {'adapter': 'fishAudio', 'baseUrl': 'wss://voice.test/v1'}
        document['slots']['tts'] = {'profile': 'voice', 'model': 'fixture'}
        def handler(request):
            requests.append(json.loads(request.content))
            stream = Chunks(('data: ' + json.dumps({'choices': [{'delta': {
                'content': '{"action":"GUIDE","hint":"Give room."}'}}]}) + '\n\ndata: [DONE]\n\n').encode())
            streams.append(stream)
            return sse_response(stream=stream)
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            registry = ProviderRegistry(document, None, client=client)
            result = await decide(command(), lambda: registry)
            assert result.state == 'completed' and result.decision['hint'] == 'Give room.'
            assert requests[0]['response_format'] == {'type': 'json_object'}
            assert requests[0]['temperature'] == .3 and requests[0]['max_tokens'] == 500
            assert len(requests) == 1 and all(stream.closed for stream in streams)
        assert client.is_closed
    asyncio.run(run())


def test_result_snapshots_and_identity_are_immutable():
    value = {'hint': 'Private.', 'plan': ['Keep room.']}
    result = ReflectionResult('decision', 1, value, {'reflection': True, 'llm': True, 'tts': True}, 'completed')
    value['plan'].append('mutated')
    assert result.decision['plan'] == ('Keep room.',)
    with pytest.raises(TypeError):
        result.available['tts'] = False
    assert replace(result, generation=2).generation == 2
