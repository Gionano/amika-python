"""Saved-slot HTTP routing, deadlines, cancellation and actual cleanup owners."""

import asyncio
import json
import time

import httpx
import pytest

from amika.conversation.automation import Cancellation
from amika.conversation.coordinator import StageCleanupError
from amika.providers import ProviderError, ProviderRegistry
from amika.providers.errors import ProviderCleanupError
from amika.vision.vision_routing import ConversationVisionRouter
from test_providers import Chunks, Secrets, config, sse_response
from test_vision_routing import AVAILABLE, SESSIONS, Provider, Registry, Stream


@pytest.mark.parametrize('json_mode', [False, True])
def test_saved_router_http_stream_uses_exact_model_json_and_credentials(json_mode):
    async def check():
        requests, responses = [], []

        async def handler(request):
            requests.append((request, json.loads(request.content)))
            response = sse_response(
                {'choices': [{'delta': {'reasoning_content': 'private reasoning', 'content': '{"target":'}}]},
                {'choices': [{'delta': {'content': '"screen","question":"private resolved error"}'}}]},
                '[DONE]')
            responses.append((response, response.stream))
            return response

        document = config(slot='router', model='saved-router',
            profile={'apiKeyEnv': 'FIXTURE_KEY', 'flags': {'supportsJsonMode': json_mode}})
        document['slots']['llm'] = {'profile': 'provider', 'model': 'must-not-use-chat-model'}
        secrets = Secrets({'apiKey': 'fixture-private-key'})
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            registry = ProviderRegistry(document, secrets, client=client)
            router = ConversationVisionRouter()
            result = await router.route('Lihat ini', registry=registry,
                history=[{'role': 'user', 'content': 'Ada error di layar.'}])
            assert (result.target, result.question, result.method) == ('screen', 'private resolved error', 'model')
            assert len(requests) == 1
            request, body = requests[0]
            assert str(request.url) == 'https://provider.test/v1/chat/completions'
            assert request.headers['Authorization'] == 'Bearer fixture-private-key'
            assert body['model'] == 'saved-router'
            assert body['max_tokens'] == 200
            assert body['stream'] is True
            assert body.get('response_format') == ({'type': 'json_object'} if json_mode else None)
            assert secrets.requests == [('provider', 'https://provider.test/v1', 'router')]
            assert set(registry._instances) == {'router'}
            assert responses[0][0].is_closed
            assert responses[0][1].closed
            assert not client.is_closed, 'The caller retains registry/client lifetime.'
            assert 'private' not in repr(result)
            await registry.aclose()
    asyncio.run(check())


def test_fragmented_utf8_sse_routes_without_complete_accumulation_shortcut():
    async def check():
        raw = ('data: ' + json.dumps({'choices': [{'delta': {'content':
            '{"target":"webcam","question":"Apa warna baju café?"}'}}]}, ensure_ascii=False)
            + '\n\ndata: [DONE]\n\n').encode('utf-8')
        stream = Chunks(*(raw[index:index + 1] for index in range(len(raw))))
        async with httpx.AsyncClient(transport=httpx.MockTransport(
                lambda _: sse_response(stream=stream))) as client:
            registry = ProviderRegistry(config(slot='router'), None, client=client)
            result = await ConversationVisionRouter().route('Lihat ini', registry=registry)
            assert result.question == 'Apa warna baju café?'
            assert result.target == 'webcam'
            assert stream.closed
    asyncio.run(check())


@pytest.mark.parametrize(('status', 'reason'), [(401, 'authentication'), (429, 'rate_limit')])
def test_router_http_failure_preserves_bounded_provider_retries_without_exposing_body(status, reason):
    async def check():
        requests = []

        def handler(request):
            requests.append(request)
            return httpx.Response(status, text='fixture-private-credential/private-vision')

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            registry = ProviderRegistry(config(slot='router'), None, client=client)
            result = await ConversationVisionRouter().route('Lihat ini', registry=registry,
                availability={'webcam': True})
            assert (result.target, result.reason) == ('webcam', reason)
            assert len(requests) == (3 if status == 429 else 1)
            assert 'private' not in repr(result)
    asyncio.run(check())


class WaitingStream(Stream):
    async def __anext__(self):
        self.provider.started.set()
        await self.provider.release.wait()
        return await super().__anext__()


class WaitingProvider(Provider):
    def __init__(self, raw='{"target":"webcam"}'):
        super().__init__(raw)
        self.started = asyncio.Event()
        self.release = asyncio.Event()

    def stream(self, request):
        self.requests.append(request)
        self.iterator = WaitingStream(self)
        return self.iterator


def test_total_deadline_cancels_clean_stream_and_never_accepts_late_decision():
    async def check():
        provider = WaitingProvider()
        router = ConversationVisionRouter(deadline_seconds=.02)
        started = time.perf_counter()
        result = await router.route('Lihat ini', registry=Registry(provider), availability={'screen': True})
        assert (result.target, result.reason) == ('screen', 'timeout')
        assert time.perf_counter() - started < 1
        assert provider.closed == 1
        assert not router.retained_owners
        provider.release.set()
        await asyncio.sleep(0)
        assert result.target == 'screen'
    asyncio.run(check())


def test_deadline_clamps_above_five_seconds_and_rejects_invalid_values():
    assert ConversationVisionRouter(deadline_seconds=50).deadline_seconds == 5
    assert ConversationVisionRouter(deadline_seconds=0).deadline_seconds == .001
    for value in (True, 'five', None, float('nan'), float('inf')):
        with pytest.raises(ProviderError) as error:
            ConversationVisionRouter(deadline_seconds=value)
        assert error.value.code == 'BAD_REQUEST'


@pytest.mark.parametrize('cancel_method', ['user', 'dispose', 'task'])
def test_cancellation_closes_iterator_and_returns_no_fallback_or_late_decision(cancel_method):
    async def check():
        provider = WaitingProvider()
        router = ConversationVisionRouter()
        cancellation = Cancellation()
        task = asyncio.create_task(router.route('Lihat ini', registry=Registry(provider),
            cancel_event=cancellation))
        await provider.started.wait()
        if cancel_method == 'user':
            cancellation.cancel()
        elif cancel_method == 'dispose':
            router.dispose()
        else:
            task.cancel()
        expected = asyncio.CancelledError if cancel_method == 'task' else ProviderError
        with pytest.raises(expected) as error:
            await task
        if cancel_method != 'task':
            assert error.value.code == 'ABORTED'
        assert provider.closed == 1
        assert not router.retained_owners
        provider.release.set()
        await asyncio.sleep(0)
    asyncio.run(check())


def test_pre_cancelled_or_disposed_router_never_discovers_provider():
    async def check():
        router = ConversationVisionRouter()
        registry = Registry(Provider())
        cancelled = asyncio.Event()
        cancelled.set()
        with pytest.raises(ProviderError) as error:
            await router.route('Lihat ini', registry=registry, cancel_event=cancelled)
        assert error.value.code == 'ABORTED'
        router.dispose()
        with pytest.raises(ProviderError) as error:
            await router.route('Lihat layar', registry=registry)
        assert error.value.code == 'ABORTED'
        assert registry.slots == []
    asyncio.run(check())


@pytest.mark.parametrize('changed', ['internal', 'external', 'callback_failure'])
def test_source_revision_change_discards_model_and_retired_focus(changed):
    async def check():
        provider = WaitingProvider('{"target":"screen"}')
        router = ConversationVisionRouter()
        router.remember(['screen'], SESSIONS)
        active = True

        def current():
            if changed == 'callback_failure' and not active:
                raise RuntimeError('private capture context')
            return active

        task = asyncio.create_task(router.route('Lihat ini', registry=Registry(provider),
            capture_sessions=SESSIONS, availability=AVAILABLE, revision_current=current))
        await provider.started.wait()
        if changed == 'internal':
            router.retire_source('screen')
        else:
            active = False
        provider.release.set()
        result = await task
        assert (result.target, result.reason, result.method) == ('both', 'source_changed', 'fallback')
        assert provider.closed == 1
    asyncio.run(check())


class FailingCloseStream(Stream):
    async def aclose(self):
        self.provider.closed += 1
        raise RuntimeError('fixture-private-cleanup-detail')


class FailingCloseProvider(Provider):
    def stream(self, request):
        self.requests.append(request)
        self.iterator = FailingCloseStream(self)
        return self.iterator


@pytest.mark.parametrize('failure', [None, ProviderError('AUTH')])
def test_failed_iterator_close_retains_actual_owner_and_cannot_fallback_or_restart(failure):
    async def check():
        provider = FailingCloseProvider(failure=failure)
        registry = Registry(provider)
        router = ConversationVisionRouter()
        with pytest.raises(ProviderCleanupError) as error:
            await router.route('Lihat ini', registry=registry)
        assert error.value.owner is provider.iterator
        assert 'private' not in str(error.value)
        assert router.retained_owners == [provider.iterator]
        assert provider.closed == 1
        assert not registry.closed
        with pytest.raises(ProviderCleanupError) as again:
            await router.route('Lihat layar', registry=registry)
        assert again.value.owner is provider.iterator
        assert registry.slots == ['router']
    asyncio.run(check())


class UncooperativeStream(Stream):
    async def __anext__(self):
        self.provider.started.set()
        try:
            await self.provider.release.wait()
        except asyncio.CancelledError:
            await self.provider.release.wait()
        return await super().__anext__()


class UncooperativeProvider(WaitingProvider):
    def stream(self, request):
        self.requests.append(request)
        self.iterator = UncooperativeStream(self)
        return self.iterator


def test_uncooperative_pull_retains_pending_task_instead_of_claiming_cleanup():
    async def check():
        provider = UncooperativeProvider()
        router = ConversationVisionRouter(deadline_seconds=.01)
        with pytest.raises(ProviderCleanupError) as error:
            await router.route('Lihat ini', registry=Registry(provider))
        owner = error.value.owner
        assert isinstance(owner, asyncio.Task) and not owner.done()
        assert provider.closed == 0
        assert router.retained_owners == [owner]
        provider.release.set()
        await asyncio.wait([owner], timeout=1)
        assert owner.done()
        assert provider.closed == 1
    asyncio.run(check())


def test_native_http_response_close_failure_retains_response_owner():
    class BadClose(Chunks):
        async def aclose(self):
            raise RuntimeError('fixture-private-response-cleanup')

    async def check():
        raw = b'data: {"choices":[{"delta":{"content":"{\\"target\\":\\"screen\\"}"}}]}\n\ndata: [DONE]\n\n'
        response = sse_response(stream=BadClose(raw))
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _: response)) as client:
            registry = ProviderRegistry(config(slot='router'), None, client=client)
            router = ConversationVisionRouter()
            with pytest.raises(ProviderCleanupError) as error:
                await router.route('Lihat ini', registry=registry)
            assert error.value.owner is response
            assert router.retained_owners == [response]
            assert 'private' not in str(error.value)
            assert not client.is_closed
    asyncio.run(check())


@pytest.mark.parametrize('stage_failure', [False, True])
def test_nested_cleanup_failure_preserves_actual_owner(stage_failure):
    async def check():
        owner = object()
        failure = StageCleanupError(owner) if stage_failure else ProviderCleanupError(owner)
        provider = Provider(failure=failure)
        router = ConversationVisionRouter()
        with pytest.raises(ProviderCleanupError) as error:
            await router.route('Lihat ini', registry=Registry(provider))
        assert error.value.owner is owner
        assert router.retained_owners == [owner]
        assert provider.closed == 1
    asyncio.run(check())


def test_ownerless_cleanup_code_retains_iterator_instead_of_using_fallback():
    async def check():
        provider = Provider(failure=ProviderError('CLEANUP'))
        router = ConversationVisionRouter()
        with pytest.raises(ProviderCleanupError) as error:
            await router.route('Lihat ini', registry=Registry(provider))
        assert error.value.owner is provider.iterator
        assert router.retained_owners == [provider.iterator]
    asyncio.run(check())
