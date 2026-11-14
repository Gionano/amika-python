import asyncio
from concurrent.futures import CancelledError
from dataclasses import FrozenInstanceError, replace
import threading
import time
from types import SimpleNamespace

import pytest

from amika.core.worker import AsyncWorker
from amika.providers import ProviderError
import amika.vision.exchange as exchange_module
from amika.vision.exchange import InspectionRequest, VisionExchange
from amika.vision.vision_routing import RoutingDecision


@pytest.fixture
def worker_factory():
    workers = []

    async def handler(operation):
        return await operation()

    def create():
        worker = AsyncWorker(handler).start()
        workers.append(worker)
        return worker

    yield create
    for worker in workers:
        assert worker.close(timeout=2)


def decision(target='screen', question='Inspect the selected error.'):
    sources = ('screen', 'webcam') if target == 'both' else (target,)
    return RoutingDecision(target, question, sources, 'fixture')


def context(sources=('screen',), status='fresh'):
    return {'requested': True, 'sources': [
        {'source': source, 'status': status,
         **({'description': f'Fixture {source} observation.'} if status == 'fresh' else {})}
        for source in sources]}


def wait_for(predicate):
    deadline = time.monotonic() + 2
    while time.monotonic() < deadline:
        result = predicate()
        if result:
            return result
        threading.Event().wait(.001)
    pytest.fail('The bounded worker fixture did not reach its expected state.')


def assert_error(future, code):
    with pytest.raises(ProviderError) as caught:
        future.result(timeout=2)
    assert caught.value.code == code


def test_request_is_frozen_and_question_is_private():
    request = InspectionRequest('request-1', 'turn-1', 1, ('screen',), 'private question')
    assert request.sources == ('screen',)
    assert 'private question' not in repr(request)
    with pytest.raises(FrozenInstanceError):
        request.generation = 2


@pytest.mark.parametrize('field,value', [
    ('request_id', ''), ('request_id', ' request'), ('turn_id', '\ud800'),
    ('generation', 0), ('generation', True), ('generation', 1 << 53),
    ('sources', ['screen']), ('sources', ('webcam', 'screen')),
    ('sources', ('screen', 'screen')), ('sources', ()),
    ('question', 'bad\nquestion'), ('question', 'bad\x7fquestion'),
    ('question', '\ud800'), ('question', 'x' * 601), ('question', '\U0001f600' * 301),
])
def test_request_rejects_unbounded_or_invalid_fields(field, value):
    values = dict(request_id='request-1', turn_id='turn-1', generation=1,
                  sources=('screen',), question='Inspect this.')
    values[field] = value
    with pytest.raises(ValueError):
        InspectionRequest(**values)


@pytest.mark.parametrize('target', ['screen', 'webcam', 'both'])
def test_worker_roundtrip_retains_turn_sources_and_copies_context(worker_factory, target):
    worker = worker_factory()
    exchange = VisionExchange('turn-3', 3)
    owner = threading.get_ident()
    worker_threads = []

    async def inspect():
        worker_threads.append(threading.get_ident())
        exchange.bind()
        exchange.bind()
        return await exchange.inspect(decision(target))

    assert exchange.settled and not exchange.pending and exchange.take_request() is None
    future = worker.submit(inspect)
    request = wait_for(exchange.take_request)
    assert request.turn_id == 'turn-3' and request.generation == 3
    assert request.sources == decision(target).sources
    assert worker_threads and worker_threads[0] != owner
    assert exchange.pending and not exchange.settled
    original = context(request.sources)
    assert exchange.complete(request, original)
    original['sources'][0]['description'] = 'changed after delivery'
    result = future.result(timeout=2)
    assert result['sources'][0]['description'] == f'Fixture {request.sources[0]} observation.'
    with pytest.raises(TypeError):
        result['sources'][0]['description'] = 'changed'
    assert exchange.settled and not exchange.pending and exchange.take_request() is None
    assert not exchange.complete(request, context(request.sources))


def test_response_requires_exact_delivered_identity_and_accepts_only_once(worker_factory):
    worker = worker_factory()
    exchange = VisionExchange('turn-1', 1)
    future = worker.submit(lambda: exchange.inspect(decision()))
    wait_for(lambda: exchange.pending)
    assert not exchange.complete(exchange._request, context())
    request = exchange.take_request()
    assert exchange.take_request() is None
    copied = replace(request)
    assert copied == request and copied is not request
    assert not exchange.complete(copied, context())
    assert not exchange.complete(replace(request, generation=2), context())
    assert exchange.complete(request, context())
    assert not exchange.complete(request, context())
    future.result(timeout=2)
    assert not exchange.complete(request, context())


@pytest.mark.parametrize('invalid', [
    None, {}, {'requested': False, 'sources': [{'source': 'screen', 'status': 'off'}]},
    {'requested': True, 'sources': []}, context(('webcam',)),
    context(('screen', 'webcam')), context(('screen',), 'current'),
    context(('screen',), 'recent'),
    {'requested': True, 'sources': [{'source': 'screen', 'status': 'fresh'}]},
    {'requested': True, 'sources': [{'source': 'screen', 'status': 'failed',
                                    'description': 'old observation'}]},
    {'requested': True, 'sources': [{'source': 'screen', 'status': 'fresh',
                                    'description': '\ud800'}]},
    {'requested': True, 'sources': [{'source': 'screen', 'status': 'fresh',
                                    'description': 'x' * 8193}]},
    {'requested': True, 'sources': [{'source': 'screen', 'status': 'off',
                                    'image': b'private-image'}]},
])
def test_invalid_response_does_not_consume_request(worker_factory, invalid):
    worker = worker_factory()
    exchange = VisionExchange('turn-1', 1)
    future = worker.submit(lambda: exchange.inspect(decision()))
    request = wait_for(exchange.take_request)
    assert not exchange.complete(request, invalid)
    assert exchange.pending
    assert exchange.complete(request, context())
    future.result(timeout=2)
    assert exchange.settled


@pytest.mark.parametrize('sources', [('screen',), ('webcam',), ('webcam', 'screen')])
def test_both_inspection_requires_every_source_in_selected_order(worker_factory, sources):
    worker = worker_factory()
    exchange = VisionExchange('turn-1', 1)
    future = worker.submit(lambda: exchange.inspect(decision('both')))
    request = wait_for(exchange.take_request)
    assert not exchange.complete(request, context(sources))
    assert exchange.complete(request, context(('screen', 'webcam')))
    future.result(timeout=2)


@pytest.mark.parametrize('status', ['off', 'failed', 'retired'])
def test_fresh_inspection_can_report_unavailable_source_without_cache(worker_factory, status):
    worker = worker_factory()
    exchange = VisionExchange('turn-1', 1)
    future = worker.submit(lambda: exchange.inspect(decision()))
    request = wait_for(exchange.take_request)
    assert exchange.complete(request, context(status=status))
    result = future.result(timeout=2)
    assert result['sources'][0]['status'] == status
    assert 'description' not in result['sources'][0]


@pytest.mark.parametrize('external', [False, True])
def test_cancellation_before_request_publication(worker_factory, external):
    worker = worker_factory()
    exchange = VisionExchange('turn-1', 1)
    cancelled = threading.Event()
    if external:
        cancelled.set()
    else:
        assert exchange.cancel()
        assert not exchange.cancel()
    future = worker.submit(lambda: exchange.inspect(decision(), cancel_event=cancelled))
    assert_error(future, 'ABORTED')
    assert exchange.settled and not exchange.pending and exchange.take_request() is None


@pytest.mark.parametrize('delivered', [False, True])
def test_cancellation_fences_pending_and_delivered_requests(worker_factory, delivered):
    worker = worker_factory()
    exchange = VisionExchange('turn-1', 1)
    future = worker.submit(lambda: exchange.inspect(decision()))
    wait_for(lambda: exchange.pending)
    request = exchange.take_request() if delivered else exchange._request
    assert exchange.cancel()
    assert not exchange.cancel()
    assert not exchange.complete(request, context())
    assert_error(future, 'ABORTED')
    assert exchange.settled and not exchange.pending and exchange.take_request() is None


def test_external_cancellation_can_read_exchange_without_lock_inversion(worker_factory):
    worker = worker_factory()
    exchange = VisionExchange('turn-1', 1)
    cancelled = threading.Event()

    class ReadsExchange:
        def is_set(self):
            exchange.pending
            return cancelled.is_set()

    future = worker.submit(lambda: exchange.inspect(decision(), cancel_event=ReadsExchange()))
    request = wait_for(exchange.take_request)
    cancelled.set()
    assert_error(future, 'ABORTED')
    assert exchange.settled and not exchange.complete(request, context())


def test_cancel_wins_over_a_response_queued_to_worker(worker_factory):
    worker = worker_factory()
    exchange = VisionExchange('turn-1', 1)
    future = worker.submit(lambda: exchange.inspect(decision()))
    request = wait_for(exchange.take_request)
    blocked, release = threading.Event(), threading.Event()

    async def block_loop():
        blocked.set()
        assert release.wait(2)

    blocker = worker.submit(block_loop)
    try:
        assert blocked.wait(2)
        assert exchange.complete(request, context())
        exchange.cancel()
    finally:
        release.set()
    blocker.result(timeout=2)
    assert_error(future, 'ABORTED')
    assert exchange.settled


def test_cancelled_concurrent_future_retires_python_waiter(worker_factory):
    worker = worker_factory()
    exchange = VisionExchange('turn-1', 1)
    future = worker.submit(lambda: exchange.inspect(decision()))
    request = wait_for(exchange.take_request)
    assert future.cancel()
    with pytest.raises(CancelledError):
        future.result(timeout=2)
    wait_for(lambda: exchange.settled)
    assert not exchange.pending and not exchange.complete(request, context())
    assert_error(worker.submit(lambda: exchange.inspect(decision())), 'BAD_REQUEST')


def test_worker_shutdown_drains_inspection_waiter(worker_factory):
    worker = worker_factory()
    exchange = VisionExchange('turn-1', 1)
    future = worker.submit(lambda: exchange.inspect(decision()))
    request = wait_for(exchange.take_request)
    assert worker.close(timeout=2)
    assert future.cancelled() and exchange.settled
    assert not exchange.pending and not exchange.complete(request, context())


@pytest.mark.parametrize('kind', ['raises', 'nonbool'])
def test_invalid_external_cancellation_sanitizes_private_exception(worker_factory, kind):
    worker = worker_factory()
    exchange = VisionExchange('turn-1', 1)

    class InvalidCancellation:
        def is_set(self):
            if kind == 'raises':
                raise RuntimeError('private cancellation detail')
            return 1

    future = worker.submit(lambda: exchange.inspect(decision(),
                                                   cancel_event=InvalidCancellation()))
    assert_error(future, 'BAD_REQUEST')
    assert exchange.settled and exchange.take_request() is None
    assert 'private cancellation detail' not in str(future.exception())


def test_timeout_retires_request_and_rejects_late_response(worker_factory):
    worker = worker_factory()
    exchange = VisionExchange('turn-1', 1)
    future = worker.submit(lambda: exchange.inspect(decision(), timeout=.03))
    request = wait_for(exchange.take_request)
    assert_error(future, 'TIMEOUT')
    assert exchange.settled and not exchange.pending and not exchange.complete(request, context())


@pytest.mark.parametrize('timeout', [None, True, 0, -1, float('inf'), float('nan')])
def test_invalid_deadline_cannot_publish_request(worker_factory, timeout):
    worker = worker_factory()
    exchange = VisionExchange('turn-1', 1)
    future = worker.submit(lambda: exchange.inspect(decision(), timeout=timeout))
    assert_error(future, 'BAD_REQUEST')
    assert exchange.settled and exchange.take_request() is None


@pytest.mark.parametrize('invalid', [
    SimpleNamespace(target='conversation', sources=(), question=''),
    SimpleNamespace(target='screen', sources=['screen'], question='Inspect this.'),
    SimpleNamespace(target='screen', sources=('webcam',), question='Inspect this.'),
    SimpleNamespace(target='both', sources=('webcam', 'screen'), question='Inspect this.'),
    SimpleNamespace(target='screen', sources=('screen',), question='x' * 601),
    SimpleNamespace(target='screen', sources=('screen',), question='bad\tquestion'),
])
def test_invalid_decision_cannot_publish_request(worker_factory, invalid):
    worker = worker_factory()
    exchange = VisionExchange('turn-1', 1)
    future = worker.submit(lambda: exchange.inspect(invalid))
    assert_error(future, 'BAD_REQUEST')
    assert exchange.settled and exchange.take_request() is None


def test_concurrent_and_second_inspections_cannot_replace_first_request(worker_factory):
    worker = worker_factory()
    exchange = VisionExchange('turn-1', 1)
    first = worker.submit(lambda: exchange.inspect(decision()))
    request = wait_for(exchange.take_request)
    assert_error(worker.submit(lambda: exchange.inspect(decision('webcam'))), 'BAD_REQUEST')
    assert exchange.pending
    assert exchange.complete(request, context())
    first.result(timeout=2)
    assert_error(worker.submit(lambda: exchange.inspect(decision())), 'BAD_REQUEST')
    assert exchange.settled and exchange.take_request() is None


def test_binding_cannot_move_exchange_to_another_worker_loop(worker_factory):
    first, second = worker_factory(), worker_factory()
    exchange = VisionExchange('turn-1', 1)

    async def bind():
        exchange.bind()
        exchange.bind()

    first.submit(bind).result(timeout=2)
    with pytest.raises(RuntimeError, match='owning worker loop'):
        second.submit(bind).result(timeout=2)


def clock_facade(monkeypatch, wait):
    clock = [0.0]
    actual_loop = None
    proxy_loop = None

    def get_loop():
        nonlocal actual_loop, proxy_loop
        if actual_loop is None:
            actual_loop = asyncio.get_running_loop()
            proxy_loop = SimpleNamespace(time=lambda: clock[0],
                create_future=actual_loop.create_future, is_closed=actual_loop.is_closed,
                call_soon_threadsafe=actual_loop.call_soon_threadsafe)
        return proxy_loop

    async def fixture_wait(waiters, *, timeout):
        return await wait(waiters, timeout, clock)

    monkeypatch.setattr(exchange_module, 'asyncio',
        SimpleNamespace(get_running_loop=get_loop, wait=fixture_wait))


def test_deadline_is_clamped_to_45_seconds_without_wall_clock_wait(worker_factory, monkeypatch):
    exchange = VisionExchange('turn-1', 1)
    waits = []

    async def wait(waiters, timeout, clock):
        waits.append(timeout)
        clock[0] += 30
        return set(), set()

    clock_facade(monkeypatch, wait)
    future = worker_factory().submit(lambda: exchange.inspect(decision(), timeout=999))
    assert_error(future, 'TIMEOUT')
    assert waits == [.01, .01]
    assert exchange.settled


def test_response_after_deadline_is_rejected_even_when_wait_returns_done(worker_factory, monkeypatch):
    exchange = VisionExchange('turn-1', 1)

    async def wait(waiters, timeout, clock):
        request = exchange.take_request()
        assert exchange.complete(request, context())
        await asyncio.sleep(0)
        clock[0] = 45.001
        return set(waiters), set()

    clock_facade(monkeypatch, wait)
    future = worker_factory().submit(lambda: exchange.inspect(decision()))
    assert_error(future, 'TIMEOUT')
    assert exchange.settled
