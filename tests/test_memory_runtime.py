"""Native loop bridge retirement and failed-close ownership remain observable."""

import asyncio
from threading import Event, get_ident
import time

import pytest

from amika.conversation.automation import Cancellation
from amika.core.worker import AsyncWorker
from amika.memory.errors import MemoryError
from amika.memory.runtime import MemoryRuntime


class Manager:
    def __init__(self):
        self.token = None
        self.started = Event()
        self.pull_closed = Event()
        self.allow_close = True
        self.closed = False
        self.close_calls = 0
        self.retained_owners = []

    async def open(self):
        self.token = object()
        return {'revision': 0, 'recordsJobs': [], 'jobs': {'queued': 0}}

    def capture_context(self):
        return self.token

    def generation_current(self, token):
        return token is not None and token is self.token and not self.closed

    def invalidate(self):
        self.token = None

    def bundle_current(self, bundle):
        return self.generation_current(bundle.get('_context'))

    async def query(self, query, *, history=(), cancel_event=None):
        self.started.set()
        try:
            while not cancel_event.is_set():
                await asyncio.sleep(.005)
            raise MemoryError('ABORTED')
        finally:
            self.pull_closed.set()

    async def close(self):
        self.close_calls += 1
        if not self.allow_close:
            return False
        self.closed = True
        return True


def runtime(**kwargs):
    manager = Manager()
    return MemoryRuntime(None, None, manager_factory=lambda: manager, **kwargs), manager


class ManagedService:
    base_url = 'http://127.0.0.1:54000'

    def __init__(self, manager):
        self.manager = manager
        self.running = self.cleanup_pending = self.allow_close = True
        self.stop_threads = []

    def close(self):
        assert self.manager.closed
        self.stop_threads.append(get_ident())
        self.running = False
        if self.allow_close:
            self.cleanup_pending = False
        return not self.cleanup_pending


def test_runtime_constructor_and_status_are_lazy_until_explicit_open():
    owner, manager = runtime()
    assert owner._worker is None and owner.capture_context() is None
    with pytest.raises(MemoryError):
        owner.submit('status')
    result = owner.submit('open').result(1)
    assert result['jobs'] == [] and result['jobCounts'] == {'queued': 0}
    assert owner.ready and owner.current(manager.token)
    assert owner.shutdown()


def test_explicit_memory_open_owns_one_managed_service_off_thread(monkeypatch):
    from amika.memory import managed_embedding

    start_threads = []
    launched = Event()
    provider_closed = Event()

    class Provider:
        def __init__(self, selected):
            assert selected is service

        async def aclose(self):
            assert manager.closed and service.cleanup_pending
            provider_closed.set()

    monkeypatch.setattr(managed_embedding, 'ManagedLocalEmbedding', Provider)

    def factory(cancel):
        assert not cancel.is_set()
        start_threads.append(get_ident())
        launched.set()
        return service

    owner, manager = runtime(managed_bge_factory=factory)
    service = ManagedService(manager)
    manager.status = manager.open
    assert start_threads == [] and owner._worker is None
    try:
        assert owner.submit('open').result(1)['managedEmbedding'] == 'starting'
        assert owner.ready and launched.wait(1)
        deadline = time.monotonic() + 1
        while time.monotonic() < deadline:
            result = owner.submit('status').result(1)
            if result['managedEmbedding'] == 'ready':
                break
        assert result['managedEmbedding'] == 'ready' and service.base_url not in str(result)
        assert isinstance(owner._managed_embedding(), Provider)
        assert owner.submit('open').result(1)['managedEmbedding'] == 'ready'
        assert len(start_threads) == 1 and start_threads[0] not in (get_ident(), owner._worker._thread.ident)
        service.running = False
        assert owner.submit('status').result(1)['managedEmbedding'] == 'cleanup_pending'
        assert owner.ready
    finally:
        assert owner.shutdown()
    assert service.stop_threads and all(value != get_ident() for value in service.stop_threads)
    assert provider_closed.is_set()
    assert not service.cleanup_pending


def test_close_signals_pending_start_and_retires_late_service_after_manager():
    started, cancelled, release = Event(), Event(), Event()

    def factory(signal):
        started.set()
        if signal.wait(2):
            cancelled.set()
        release.wait(2)
        return service

    owner, manager = runtime(managed_bge_factory=factory)
    service = ManagedService(manager)
    try:
        owner.submit('open').result(1)
        assert started.wait(1)
        manager.allow_close = False
        assert not owner.close() and cancelled.wait(1)
        release.set()
        assert not owner.close() and not service.stop_threads
        manager.allow_close = True
        assert owner.shutdown()
        assert len(service.stop_threads) == 1 and not service.cleanup_pending
    finally:
        release.set()
        manager.allow_close = True
        assert owner.shutdown()


def test_start_failure_retains_exact_owner_until_cleanup_can_retry():
    def factory(_signal):
        raise MemoryError('CLEANUP', retained_owners=(service,))

    owner, manager = runtime(managed_bge_factory=factory)
    service = ManagedService(manager)
    service.allow_close = False
    manager.status = manager.open
    try:
        owner.submit('open').result(1)
        deadline = time.monotonic() + 1
        while time.monotonic() < deadline:
            result = owner.submit('status').result(1)
            if result['managedEmbedding'] == 'cleanup_pending':
                break
        assert result['managedEmbedding'] == 'cleanup_pending'
        assert owner.ready and owner._bge_owners == [service]
        assert not owner.shutdown(.1) and service.stop_threads
        assert service.cleanup_pending and owner._worker._thread.is_alive()
        service.allow_close = True
        assert owner.shutdown()
        assert not service.cleanup_pending and not owner._bge_owners
    finally:
        service.allow_close = True
        assert owner.shutdown()


def test_false_manager_close_keeps_the_live_worker_reachable():
    owner, manager = runtime()
    owner.submit('open').result(1)
    manager.allow_close = False
    owner.close()
    deadline = time.monotonic() + 1
    while not owner._close_future.done() and time.monotonic() < deadline:
        time.sleep(.005)
    assert not owner.close() and owner._worker._thread.is_alive()
    assert owner._worker._closing is False and manager.close_calls >= 1
    manager.allow_close = True
    assert owner.shutdown() and not owner._worker._thread.is_alive()


def test_bridge_cancellation_waits_for_the_actual_pull_cleanup():
    owner, manager = runtime()
    owner.submit('open').result(1)
    cancellation = Cancellation()

    async def check():
        query = asyncio.create_task(owner.query('Private original fixture.', (), cancellation))
        deadline = time.monotonic() + 1
        while not manager.started.is_set() and time.monotonic() < deadline:
            await asyncio.sleep(.005)
        assert manager.started.is_set()
        cancellation.cancel()
        with pytest.raises(MemoryError):
            await asyncio.wait_for(query, 1)
        assert manager.pull_closed.is_set() and owner.retained_owners == []

    try:
        asyncio.run(check())
    finally:
        assert owner.shutdown()


def test_invalidation_immediately_retires_an_already_captured_token():
    owner, manager = runtime()
    owner.submit('open').result(1)
    token = owner.capture_context()
    owner.invalidate()
    assert not owner.current(token) and owner.capture_context() is None
    assert owner.shutdown()


def test_non_cleanup_error_still_exposes_the_managers_retained_native_owner():
    owner, manager = runtime()
    native_owner = object()

    async def failed_status():
        manager.retained_owners.append(native_owner)
        manager.halted = True
        raise MemoryError('MEMORY_STORAGE')

    manager.status = failed_status
    owner.submit('open').result(1)
    with pytest.raises(MemoryError):
        owner.submit('status').result(1)
    assert owner.halted and not owner.ready
    assert native_owner in owner.retained_owners and manager in owner.retained_owners
    assert not owner.shutdown(.1)
    assert not owner._worker._thread.is_alive()


def test_failed_worker_start_retains_actual_thread_until_late_initialization_cleanup(monkeypatch):
    release = Event()
    started = Event()

    class DelayedWorker(AsyncWorker):
        def _run(self):
            started.set()
            release.wait(1)
            super()._run()

    manager = Manager()
    worker = DelayedWorker(None)
    monkeypatch.setattr(worker._ready, 'wait', lambda timeout: False)

    def factory(handler, **kwargs):
        worker._handler = handler
        return worker

    owner = MemoryRuntime(None, None, manager_factory=lambda: manager, worker_factory=factory)
    try:
        with pytest.raises(MemoryError, match='CLEANUP'):
            owner.submit('open')
        assert started.wait(1) and worker._thread.is_alive()
        assert owner._worker is worker and worker in owner.retained_owners
        assert owner.halted and not owner.ready
        assert not owner.close() and worker._thread.is_alive()
        assert manager.close_calls == 0
        release.set()
        deadline = time.monotonic() + 1
        while not worker._ready.is_set() and time.monotonic() < deadline:
            time.sleep(.005)
        assert worker._ready.is_set()
        assert not owner.shutdown(.1)
        assert not worker._thread.is_alive()
        assert worker in owner.retained_owners
    finally:
        release.set()
        deadline = time.monotonic() + 1
        while worker._loop is None and worker._thread.is_alive() and time.monotonic() < deadline:
            time.sleep(.005)
        worker.close(timeout=1)
        assert not worker._thread.is_alive()
