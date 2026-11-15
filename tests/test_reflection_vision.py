"""Private passive reflection context, expiry and cancellation admission."""

import asyncio
import json
import time
from types import SimpleNamespace

import pytest

from amika.conversation import reflection
from amika.conversation.automation import Cancellation, ReflectionService
from amika.providers.errors import ProviderCleanupError
from test_reflection import Provider, Registry, command


def context(status='current', *, sources=('screen',)):
    return {'requested': False, 'sources': [
        {'source': source, 'status': status, 'description': 'Private observed scene.',
         'captured_at_ms': 10, 'selection_id': source + '-private-session'}
        for source in sources]}


def clock_fixture(monkeypatch, value=100.0):
    clock = [value]
    monkeypatch.setattr(reflection, 'time', SimpleNamespace(
        monotonic=lambda: clock[0], perf_counter=time.perf_counter))
    return clock


@pytest.mark.parametrize('status', ['current', 'recent'])
def test_reflection_keeps_source_status_and_untrusted_descriptions_without_provenance(monkeypatch, status):
    clock_fixture(monkeypatch)
    value = context(status, sources=('screen', 'webcam'))
    selected = command(vision=value, visionDeadline=100.25)
    value['sources'][0]['description'] = 'Later unselected scene.'
    registry = Registry(Provider('{"action":"GUIDE","hint":"Private direction."}'))
    result = asyncio.run(reflection.decide(selected, lambda: registry))
    assert result.state == 'completed' and registry.closed and registry.provider.closed
    request = registry.provider.requests[0]
    body = json.loads(request['messages'][1]['content'])
    assert body['visionContext'] == {'requested': False, 'sources': [
        {'source': source, 'status': status, 'description': 'Private observed scene.'}
        for source in ('screen', 'webcam')]}
    assert body['conversation'] == [
        {'role': 'user', 'content': 'Original question.'},
        {'role': 'assistant', 'content': 'Delivered reply.'}]
    assert request['timeouts'] == dict.fromkeys(('firstByteMs', 'idleMs', 'totalMs'), 250.0)
    assert reflection.VISUAL_CONTEXT_RULE in request['messages'][0]['content']
    encoded = json.dumps(body)
    assert all(value not in encoded for value in ('private-session', 'captured_at_ms',
        'selection_id', 'visionDeadline', 'Later unselected scene.'))
    assert 'Private observed scene.' not in repr(result) and 'Private direction.' not in repr(result)


@pytest.mark.parametrize('status', ['fresh', 'off', 'failed', 'retired'])
def test_reflection_native_context_accepts_only_passive_current_or_recent(status):
    value = context(status)
    if status in ('off', 'failed', 'retired'):
        value['sources'][0].pop('description')
    calls = []
    result = asyncio.run(reflection.decide(command(vision=value, visionDeadline=1000),
        lambda: calls.append('unexpected')))
    assert result.state == 'failed' and result.code == 'BAD_REQUEST' and not calls


@pytest.mark.parametrize('extra', ['image', 'device_id', 'screen_region', 'credentials'])
def test_private_capture_fields_are_rejected_before_provider_discovery(extra):
    value = context()
    value['sources'][0][extra] = 'Private capture payload.'
    calls = []
    result = asyncio.run(reflection.decide(command(vision=value, visionDeadline=1000),
        lambda: calls.append('unexpected')))
    assert result.code == 'BAD_REQUEST' and not calls
    assert 'Private capture payload.' not in repr(result)


@pytest.mark.parametrize('deadline', [None, True, -1, float('nan'), float('inf'), '100', 10**1000])
def test_native_context_requires_a_finite_absolute_deadline(deadline):
    calls = []
    result = asyncio.run(reflection.decide(command(vision=context(), visionDeadline=deadline),
        lambda: calls.append('unexpected')))
    assert result.code == 'BAD_REQUEST' and not calls


def test_nonempty_native_context_without_deadline_and_requested_context_are_rejected():
    calls = []
    for selected in (command(vision=context()),
            command(vision={'requested': True, 'sources': [
                {'source': 'screen', 'status': 'fresh', 'description': 'Private scene.'}]},
                visionDeadline=time.monotonic() + 5)):
        result = asyncio.run(reflection.decide(selected, lambda: calls.append('unexpected')))
        assert result.code == 'BAD_REQUEST'
    assert not calls


@pytest.mark.parametrize('during_discovery', [False, True])
def test_expired_before_dispatch_runs_ordinary_reflection_without_retired_visual_data(monkeypatch, during_discovery):
    clock = clock_fixture(monkeypatch, 100.0 if during_discovery else 100.5)
    registry = Registry()

    def factory():
        clock[0] = 100.5
        return registry

    result = asyncio.run(reflection.decide(command(vision=context(), visionDeadline=100.25), factory))
    assert result.state == 'completed'
    request = registry.provider.requests[0]
    assert json.loads(request['messages'][1]['content'])['visionContext'] == ''
    assert 'Private observed scene.' not in str(request['messages'])
    assert reflection.VISUAL_CONTEXT_RULE not in request['messages'][0]['content']
    assert request['timeouts']['totalMs'] == 30000


def test_expiry_during_prompt_construction_discards_context_before_any_provider_request(monkeypatch):
    clock = clock_fixture(monkeypatch)
    original = reflection.history_snapshot

    def delayed_history(history):
        clock[0] = 100.3
        return original(history)

    monkeypatch.setattr(reflection, 'history_snapshot', delayed_history)
    registry = Registry()
    result = asyncio.run(reflection.decide(command(vision=context(), visionDeadline=100.25), lambda: registry))
    assert result.state == 'completed'
    request = registry.provider.requests[0]
    assert json.loads(request['messages'][1]['content'])['visionContext'] == ''
    assert 'Private observed scene.' not in str(request['messages'])
    assert request['timeouts']['totalMs'] == 30000


def test_native_vision_deadline_cancels_pending_provider_and_waits_for_cleanup():
    async def check():
        exited = asyncio.Event()

        class Waiting(Provider):
            async def stream(self, request):
                self.requests.append(request)
                try:
                    await asyncio.Event().wait()
                    yield {'type': 'done'}
                finally:
                    exited.set()
                    self.closed = True

        registry = Registry(Waiting())
        result = await reflection.decide(command(vision=context(),
            visionDeadline=time.monotonic() + .04), lambda: registry)
        assert result.state == 'failed' and result.code == 'TIMEOUT' and result.decision is None
        assert exited.is_set() and registry.closed and not result.retained_owners
        assert 0 < registry.provider.requests[0]['timeouts']['totalMs'] <= 40.001
    asyncio.run(check())


@pytest.mark.parametrize('cancel', [False, True])
def test_expiry_or_cancellation_during_cleanup_never_returns_private_guidance(monkeypatch, cancel):
    clock = clock_fixture(monkeypatch)
    cancellation = Cancellation()

    class SlowCleanup(Registry):
        async def aclose(self):
            self.closed = True
            if cancel:
                cancellation.cancel()
            else:
                clock[0] = 100.3

    registry = SlowCleanup(Provider('{"action":"GUIDE","hint":"Retired private guidance."}'))
    result = asyncio.run(reflection.decide(command(vision=context(), visionDeadline=100.25),
        lambda: registry, cancellation))
    assert result.state == ('cancelled' if cancel else 'failed')
    assert result.code == ('ABORTED' if cancel else 'TIMEOUT') and result.decision is None
    assert registry.closed and registry.provider.closed and not result.retained_owners


def test_cleanup_failure_wins_over_visual_expiry_and_service_keeps_actual_owner(monkeypatch):
    clock = clock_fixture(monkeypatch)
    owner = object()

    class FailedCleanup(Registry):
        async def aclose(self):
            self.closed = True
            clock[0] = 100.3
            raise ProviderCleanupError(owner)

    registry = FailedCleanup(Provider('{"action":"SPEAK","cue":"Retired visual cue."}'))
    service = ReflectionService(lambda: registry)
    service.cancellation = Cancellation()
    result = asyncio.run(service.handle(command(vision=context(), visionDeadline=100.25)))
    assert result.code == 'CLEANUP' and result.decision is None
    assert result.retained_owners == (owner,)
    assert service.cleanup_failed and service.retained_owners == [owner]
    assert registry.closed and registry.provider.closed
