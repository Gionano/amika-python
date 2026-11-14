"""Private intent, focus, schema and bounded stream routing regressions."""

import asyncio
from dataclasses import FrozenInstanceError
import json

import pytest

from amika.providers import ProviderError
from amika.conversation.reply_parser import utf16_length
from amika.vision.vision_routing import (
    ConversationVisionRouter, MAX_STREAM_BYTES, MAX_STREAM_EVENTS,
    inspect_visual_request, routing_sources,
)


class Stream:
    def __init__(self, provider):
        self.provider = provider
        self.events = iter(provider.events)

    def __aiter__(self):
        return self

    async def __anext__(self):
        if self.provider.failure is not None:
            raise self.provider.failure
        try:
            return next(self.events)
        except StopIteration:
            raise StopAsyncIteration from None

    async def aclose(self):
        self.provider.closed += 1


class Provider:
    def __init__(self, raw='{"target":"conversation"}', *, events=None, failure=None):
        self.events = events if events is not None else [
            {'type': 'text', 'delta': raw}, {'type': 'done'}]
        self.failure = failure
        self.requests = []
        self.closed = 0
        self.iterator = None

    def stream(self, request):
        self.requests.append(request)
        self.iterator = Stream(self)
        return self.iterator


class Registry:
    def __init__(self, provider=None):
        self.provider = provider
        self.slots = []
        self.closed = False

    def get(self, slot):
        self.slots.append(slot)
        assert slot == 'router'
        return self.provider

    async def aclose(self):
        self.closed = True


def route(text, *, router=None, registry=None, **options):
    router = router or ConversationVisionRouter()
    registry = registry or Registry()
    return asyncio.run(router.route(text, registry=registry, **options))


@pytest.mark.parametrize('text', [
    'Tapi ini kan genre love polygon', 'aku lagi nonton anime ini', 'ini',
    'kamera bagus untuk merekam', 'Kamu pernah lihat anime ini?',
    'Aku sudah lihat layar itu.', 'Jangan lihat kamera', 'Tidak perlu cek layar',
    'Do not inspect the webcam', 'Jangan bandingkan kamera dengan layar',
    'Do not compare webcam and screen', 'Aku nggak lihat layar',
    'Dia bilang "lihat layar aku"', 'Dia bilang “lihat kamera”',
    'Dia bilang ‘lihat kamera’', "Dia bilang 'lihat layar'", '```lihat layar```',
    "Don't look at the screen", 'Don’t inspect the webcam',
])
def test_ordinary_historical_negated_quoted_discussion_never_discovers_router(text):
    registry = Registry(Provider('{"target":"webcam"}'))
    decision = route(text, registry=registry, availability={'screen': True, 'webcam': True})
    assert decision.target == 'conversation'
    assert decision.question == ''
    assert decision.sources == ()
    assert decision.method == 'rules'
    assert registry.slots == []
    assert not inspect_visual_request(text).genuine


@pytest.mark.parametrize(('text', 'target'), [
    ('Lihat error ini di layar', 'screen'), ('Coba lihat kameraku di webcam', 'webcam'),
    ('Lihat kameraku', 'webcam'), ('Yang aku pegang ini apa?', 'webcam'),
    ('Bandingkan yang di kamera dengan layar', 'both'),
    ('Jangan lihat kamera, tapi lihat layar', 'screen'),
    ('What is on the screen?', 'screen'), ('Ｌｉｈａｔ ｌａｙａｒ', 'screen'),
])
def test_explicit_requests_do_not_substitute_available_source_or_discover_provider(text, target):
    registry = Registry(Provider())
    decision = route(text, registry=registry, availability={'screen': False, 'webcam': False})
    assert decision.target == target
    assert decision.sources == routing_sources(target)
    assert decision.method == 'rules'
    assert registry.slots == []


@pytest.mark.parametrize(('available', 'target'), [
    ({'screen': True, 'webcam': True}, 'both'), ({'screen': True}, 'screen'),
    ({'webcam': True}, 'webcam'), ({}, 'both'), ({'screen': 'yes'}, 'both'),
])
def test_unavailable_saved_router_automatically_resolves_genuine_request(available, target):
    registry = Registry()
    decision = route('Coba lihat ini', registry=registry, availability=available)
    assert (decision.target, decision.method, decision.reason) == (target, 'fallback', 'unavailable')
    assert registry.slots == ['router']
    assert not registry.closed


@pytest.mark.parametrize('text', ['ini apa?', 'gimana ini?', 'Kenapa Manaka ini suka Tsumugu?'])
def test_ambiguous_question_with_unavailable_router_does_not_acquire_vision(text):
    decision = route(text, availability={'webcam': True})
    assert decision.target == 'conversation'
    assert decision.question == ''


def test_contextual_model_decision_is_private_immutable_and_uses_saved_router_only():
    provider = Provider('{"target":"screen","question":"What does the private screen error mean?"}')
    registry = Registry(provider)
    decision = route('Lihat ini', registry=registry,
        history=[{'role': 'user', 'content': 'Ada error di layar.'}],
        availability={'screen': True, 'webcam': True},
        observations=[{'source': 'webcam', 'description': 'Private bedroom.', 'image': b'private'}])
    assert decision.target == 'screen'
    assert decision.question == 'What does the private screen error mean?'
    assert decision.sources == ('screen',)
    assert decision.method == 'model'
    assert 'private' not in repr(decision)
    assert registry.slots == ['router']
    assert not registry.closed
    assert provider.closed == 1
    request = provider.requests[0]
    assert request['json'] is True
    assert request['_nativeCleanup'] is True
    assert request['timeouts'] == {'firstByteMs': 5000.0, 'idleMs': 5000.0, 'totalMs': 5000.0}
    context = json.loads(request['messages'][1]['content'])
    assert context['history'] == [{'role': 'user', 'content': 'Ada error di layar.'}]
    assert context['observations'] == [{'source': 'webcam', 'description': 'Private bedroom.'}]
    assert 'image' not in context['observations'][0]
    with pytest.raises(FrozenInstanceError):
        decision.target = 'webcam'


def test_character_question_uses_conversation_context_without_forcing_camera_intent():
    provider = Provider()
    decision = route('Kenapa Manaka ini suka Tsumugu?', registry=Registry(provider),
        history=[{'role': 'user', 'content': 'Aku lagi nonton Nagi no Asukara.'}],
        availability={'webcam': True})
    assert decision.target == 'conversation'
    assert len(provider.requests) == 1
    assert json.loads(provider.requests[0]['messages'][1]['content'])['history'][0]['content'].endswith('Asukara.')


@pytest.mark.parametrize('raw', [
    'not json', 'null', '[]', 'true', '{"target":"clarify"}', '{}',
    '{"target":"screen","reasoning":"private"}', '{"target":"screen","question":123}',
    '{"target":"screen","question":null}', '{"target":[]}', '{"target":"SCREEN"}',
    '{"target":"screen","target":"webcam"}', '{"target":"screen"} trailing',
    '{"target":"screen","question":"line\\nfeed"}',
    '{"target":"screen","question":"tab\\tvalue"}',
    '{"target":"screen","question":"\\u007f"}',
    '{"target":"screen","question":"\\ud800"}',
    '{"target":"screen","question":NaN}',
    json.dumps({'target': 'screen', 'question': 'x' * 601}),
    json.dumps({'target': 'screen', 'question': '😀' * 301}),
    '[' * 1200 + ']' * 1200,
])
def test_invalid_model_json_uses_deterministic_private_fallback(raw):
    provider = Provider(raw)
    decision = route('Lihat ini', registry=Registry(provider), availability={'screen': True})
    assert (decision.target, decision.reason) == ('screen', 'invalid_decision')
    assert provider.closed == 1
    assert 'private' not in repr(decision)


@pytest.mark.parametrize(('raw', 'question'), [
    ('{"target":"screen"}', ''), ('{"target":"screen","question":"  useful  "}', 'useful'),
    ('{"target":"conversation","question":"private"}', ''),
    (json.dumps({'target': 'screen', 'question': '😀' * 300}), '😀' * 300),
])
def test_valid_question_schema_and_utf16_bound(raw, question):
    assert route('Lihat ini', registry=Registry(Provider(raw))).question == question


@pytest.mark.parametrize(('code', 'reason'), [
    ('AUTH', 'authentication'), ('RATE_LIMIT', 'rate_limit'), ('SERVER', 'provider_failed'),
    ('NETWORK', 'provider_failed'), ('TIMEOUT', 'timeout'), ('BAD_RESPONSE', 'invalid_decision'),
])
def test_provider_errors_use_safe_codes_and_close_iterator(code, reason):
    provider = Provider(failure=ProviderError(code))
    decision = route('Lihat ini', registry=Registry(provider), availability={'webcam': True})
    assert (decision.target, decision.reason) == ('webcam', reason)
    assert provider.closed == 1


def test_arbitrary_provider_error_is_never_disclosed():
    provider = Provider(failure=RuntimeError('private-credential/private-description'))
    decision = route('Lihat ini', registry=Registry(provider))
    assert decision.reason == 'provider_failed'
    assert 'private' not in repr(decision)


@pytest.mark.parametrize('events', [
    [{'type': 'text', 'delta': '{"target":"screen"}'}],
    [{'type': 'done'}], [{'type': 'audio', 'data': b'private'}], [None],
    [{'type': 'text', 'delta': None}], [{'type': 'text', 'delta': '\ud800'}],
    [{'type': 'text', 'delta': '\0'}],
    [{'type': 'done'}, {'type': 'done'}],
    [{'type': 'text', 'delta': '{"target":"screen"}'}, {'type': 'done'}, {'type': 'usage'}],
    [{'type': 'text', 'delta': 'x' * (MAX_STREAM_BYTES + 1)}],
    [{'type': 'usage'}] * (MAX_STREAM_EVENTS + 1),
])
def test_stream_admission_done_and_bounds_before_accumulation(events):
    provider = Provider(events=events)
    decision = route('Lihat ini', registry=Registry(provider), availability={'webcam': True})
    assert (decision.target, decision.reason) == ('webcam', 'invalid_decision')
    assert provider.closed == 1


def test_fragmented_json_and_usage_events_are_accepted():
    events = [{'type': 'text', 'delta': part} for part in '{"target":"webcam"}']
    events.extend([{'type': 'usage', 'inputTokens': 1}, {'type': 'done'}])
    decision = route('Lihat ini', registry=Registry(Provider(events=events)))
    assert (decision.target, decision.method) == ('webcam', 'model')


SESSIONS = {'screen': {'active': True, 'session_id': 'screen-selection-1'},
    'webcam': {'active': True, 'session_id': 'webcam-selection-1'}}
AVAILABLE = {'screen': True, 'webcam': True}


def test_focus_is_router_local_selection_bound_and_cleared_on_new_topic():
    router, other = ConversationVisionRouter(), ConversationVisionRouter()
    router.remember(['screen'], SESSIONS)
    options = {'capture_sessions': SESSIONS, 'availability': AVAILABLE}
    assert route('Lihat ini', router=router, **options).target == 'screen'
    assert route('Lihat ini', router=other, **options).target == 'both'
    changed = {**SESSIONS, 'screen': {'active': True, 'session_id': 'screen-selection-2'}}
    assert route('Lihat ini', router=router, capture_sessions=changed, availability=AVAILABLE).target == 'both'
    assert route('Aku lagi nonton anime.', router=router, **options).target == 'conversation'
    assert route('Lihat ini', router=router, **options).target == 'both'
    router.remember(['webcam'], SESSIONS)
    router.retire_source('webcam')
    assert route('Lihat ini', router=router, **options).target == 'both'


@pytest.mark.parametrize('text', ['ok', 'oke!', 'okay', 'iya', 'ya', 'sip', 'makasih.', 'thanks'])
def test_acknowledgments_preserve_valid_focus(text):
    router = ConversationVisionRouter()
    router.remember(['screen'], SESSIONS)
    assert route(text, router=router).target == 'conversation'
    assert route('Lihat ini', router=router, capture_sessions=SESSIONS, availability=AVAILABLE).target == 'screen'


@pytest.mark.parametrize('snapshot', [
    {}, {'screen': {'active': False, 'session_id': 'screen-selection-1'}},
    {'screen': {'active': True}}, {'screen': {'active': True, 'session_id': ''}},
    {'screen': {'active': 'yes', 'session_id': 'screen-selection-1'}},
    {'screen': {'active': True, 'session_id': '\ud800'}},
])
def test_inactive_or_invalid_selection_cannot_establish_focus(snapshot):
    router = ConversationVisionRouter()
    router.remember(['screen'], snapshot)
    assert route('Lihat ini', router=router, capture_sessions=snapshot, availability=AVAILABLE).target == 'both'


def test_rule_private_question_normalizes_multiline_and_clips_without_splitting_surrogate():
    original = 'Lihat\nlayar\tini\r\n' + '😀' * 600
    decision = route(original)
    assert decision.target == 'screen'
    assert '\n' not in decision.question and '\t' not in decision.question
    assert utf16_length(decision.question) <= 600
    decision.question.encode('utf-8')
    assert original.startswith('Lihat\nlayar\t')


@pytest.mark.parametrize('text', [None, 42, b'lihat layar', 'x' * 32769, '😀' * 8193, '\0', '\ud800'])
def test_invalid_user_input_is_rejected_before_provider_discovery(text):
    registry = Registry(Provider())
    with pytest.raises(ProviderError) as error:
        route(text, registry=registry)
    assert error.value.code == 'BAD_REQUEST'
    assert registry.slots == []


def test_context_bounds_history_observations_and_does_not_copy_capture_selection_ids():
    provider = Provider()
    router = ConversationVisionRouter()
    router.remember(['screen'], SESSIONS)
    route('Lihat ini ' + '😀' * 800, router=router, registry=Registry(provider),
        history=[{'role': 'system', 'content': 'private instruction'},
            {'role': 'user', 'content': 'h' * 32000}],
        capture_sessions=SESSIONS, availability={'screen': True, 'webcam': 'truthy'},
        observations=[{'source': 'screen', 'description': 'a' * 2000},
            {'source': 'screen', 'description': 'duplicate'}, {'source': 'webcam', 'description': 'b' * 2000}])
    context = json.loads(provider.requests[0]['messages'][1]['content'])
    assert utf16_length(context['message']) <= 1000
    assert context['history'] == [{'role': 'user', 'content': 'h' * 2800}]
    assert [item['description'] for item in context['observations']] == ['a' * 1000, 'b' * 1000]
    assert context['availability'] == {'screen': True, 'webcam': False}
    assert context['recentVisualFocus'] == ['screen']
    assert 'screen-selection-1' not in provider.requests[0]['messages'][1]['content']


def test_source_mapping_and_lazy_constructor():
    router = ConversationVisionRouter()
    assert not router.focus
    assert routing_sources('both') == ('screen', 'webcam')
    assert routing_sources('screen') == ('screen',)
    assert routing_sources('webcam') == ('webcam',)
    for value in ('conversation', None, [], 'invalid'):
        assert routing_sources(value) == ()
