"""Native memory processing fences provider cleanup, deletion and publication."""

import asyncio
from contextlib import suppress
import json
from threading import Event

import pytest

from amika.memory.errors import MemoryError
from amika.memory.memory_manager import MemoryManager
from amika.memory.store import MemoryStore
from amika.providers.errors import ProviderCleanupError, ProviderError


async def wait_until(predicate, timeout=2):
    async def poll():
        while not predicate():
            await asyncio.sleep(.001)
    await asyncio.wait_for(poll(), timeout)


async def finish_fixture_task(task):
    if not task.done():
        task.cancel()
    with suppress(Exception, asyncio.CancelledError):
        await asyncio.wait_for(task, 2)


class Writer:
    def __init__(self, row=None, *, error=None, hold=None):
        self.row, self.error, self.hold = row, error, hold
        self.requests = []
        self.started = asyncio.Event()
        self.closed = False

    async def stream(self, request):
        self.requests.append(request)
        self.started.set()
        try:
            if self.hold is not None:
                await self.hold.wait()
            if self.error:
                raise self.error
            yield {'type': 'text', 'delta': json.dumps({'facts': [self.row] if self.row else []})}
            yield {'type': 'done'}
        finally:
            self.closed = True


class Embedding:
    def __init__(self, *, hold=None, error=None):
        self.hold, self.error = hold, error
        self.revision = 'a' * 40
        self.requests = []
        self.started = asyncio.Event()

    async def embedding_identity(self, request=None):
        return {'model': 'fixture', 'dimension': 3, 'embeddingRevision': self.revision,
                'providerFingerprint': 'f' * 64}

    async def embed(self, request):
        self.requests.append(request)
        self.started.set()
        if self.hold:
            await self.hold.wait()
        if self.error:
            raise self.error
        return {'model': 'fixture', 'dimensions': 3, 'revision': self.revision,
                'vectors': [[1., 0., 0.] for _ in request['texts']]}


class Registry:
    def __init__(self, writer=None, embedding=None, *, cleanup_hold=None, cleanup_fail=False):
        self.writer, self.embedding = writer, embedding
        self.cleanup_hold, self.cleanup_fail = cleanup_hold, cleanup_fail
        self.close_started = asyncio.Event()
        self.closed = False

    def get(self, role):
        return self.writer if role == 'memoryWriter' else self.embedding if role == 'memoryEmbedding' else None

    async def aclose(self):
        self.close_started.set()
        if self.cleanup_hold:
            await self.cleanup_hold.wait()
        if self.cleanup_fail:
            raise RuntimeError('private provider failure')
        self.closed = True


def event(identity='event_1', text='I prefer Hikari.', timestamp=1000):
    return {'id': identity, 'sessionId': 'session', 'turnId': identity + ':turn', 'speechId': identity + ':speech',
            'origin': 'conversation', 'timestamp': timestamp, 'userText': text, 'assistantText': 'I will remember your preference.'}


def fact(identity='event_1', text='I prefer Hikari.'):
    return {'subject': 'user', 'predicate': 'favorite_character', 'value': 'Hikari', 'category': 'preference',
            'sourceIds': [identity], 'quotes': [{'eventId': identity, 'speaker': 'user', 'text': text}]}


async def make(tmp_path, writer=None, embedding=None, **options):
    now = [1000]
    registries = []
    def factory():
        registry = Registry(writer, embedding, **options)
        registries.append(registry)
        return registry
    store = MemoryStore(tmp_path, now=lambda: now[0])
    manager = MemoryManager(store, factory, now=lambda: now[0], cleanup_timeout=.15)
    await manager.open()
    return manager, store, now, registries


def test_construction_is_lazy_and_explicit_open_has_reviewable_status(tmp_path):
    async def check():
        manager = MemoryManager(MemoryStore(tmp_path / 'unused'), lambda: pytest.fail('Lazy construction resolved a provider'))
        assert not (tmp_path / 'unused').exists() and manager.capture_context() is None
        assert not (await manager.status())['ready']
        await manager.open()
        status = await manager.status()
        assert status['version'] == 2 and status['ready'] and status['events'] == []
        assert await manager.close()
    asyncio.run(check())


@pytest.mark.parametrize('manual_configured', [False, True])
def test_memory_jobs_and_queries_use_the_selected_embedding_provider(tmp_path, manual_configured):
    async def check():
        managed, manual = Embedding(), Embedding() if manual_configured else None
        writer = Writer(fact())
        store = MemoryStore(tmp_path, now=lambda: 1000)
        manager = MemoryManager(store, lambda: Registry(writer, manual), now=lambda: 1000,
                                managed_embedding=lambda: managed)
        expected = manual if manual_configured else managed
        try:
            await manager.open()
            await manager.archive(event())
            await manager.process()
            expected.requests.clear()
            await manager.rebuild()
            assert (await manager.process())['processed'] == 1
            assert store.open()['vectors']['providerFingerprint'] == 'f' * 64
            await manager.query('Which character do I prefer?')
            assert [request['taskType'] for request in expected.requests] == ['document', 'query']
            if manual_configured:
                assert not managed.requests
        finally:
            assert await manager.close()

    asyncio.run(check())


def test_archive_generation_and_private_status_boundaries(tmp_path):
    async def check():
        manager, store, _, _ = await make(tmp_path)
        token = manager.capture_context()
        archived = await manager.archive(event(), context=token)
        assert archived['sequence'] == 1
        status = await manager.status()
        assert status['events'][0]['userText'] == 'I prefer Hikari.'
        diagnostic = await manager.status(include_records=False)
        assert 'events' not in diagnostic and 'Hikari' not in json.dumps(diagnostic)
        manager.invalidate()
        with pytest.raises(MemoryError) as failure:
            await manager.archive(event('event_2'), context=token)
        assert failure.value.code == 'MEMORY_STALE' and store.event('event_2') is None
        assert await manager.close()
    asyncio.run(check())


def test_extraction_waits_for_registry_cleanup_before_facts_and_jobs_complete(tmp_path):
    async def check():
        writer, release = Writer(fact()), asyncio.Event()
        manager, store, now, registries = await make(tmp_path, writer, cleanup_hold=release)
        manager.cleanup_timeout = 1
        await manager.archive(event())
        now[0] += 120_000
        task = asyncio.create_task(manager.process())
        try:
            await asyncio.wait_for(writer.started.wait(), 2)
            await asyncio.wait_for(registries[-1].close_started.wait(), 2)
            assert store.refresh()['facts'] == [] and not task.done()
            release.set()
            result = await asyncio.wait_for(task, 2)
            assert result == {'processed': 1, 'busy': False, 'code': None}
            assert store.refresh()['facts'][0]['value'] == 'Hikari'
            assert all(registry.closed for registry in registries) and writer.closed
            assert await manager.close()
        finally:
            release.set()
            await finish_fixture_task(task)
            await manager.close()
    asyncio.run(check())


def test_invalid_literal_evidence_fails_durably_and_explicit_retry_resets(tmp_path):
    async def check():
        writer = Writer(fact(text='I prefer a fabricated person.'))
        manager, store, now, _ = await make(tmp_path, writer)
        await manager.archive(event())
        now[0] += 120_000
        result = await manager.process()
        assert result['code'] == 'INVALID_EVIDENCE' and store.refresh()['facts'] == []
        job = next(job for job in store.state['jobs'] if job['type'] == 'extract')
        assert job['state'] == 'failed'
        assert (await manager.retry([job['id']]))['retried'] == [job['id']]
        writer.row = fact()
        assert (await manager.process())['processed'] == 1
        assert store.refresh()['facts'][0]['value'] == 'Hikari'
        assert await manager.close()
    asyncio.run(check())


def test_transient_provider_failure_queues_backoff_without_publishing_fact(tmp_path):
    async def check():
        writer = Writer(error=ProviderError('NETWORK'))
        manager, store, now, registries = await make(tmp_path, writer)
        await manager.archive(event())
        now[0] += 120_000
        result = await manager.process()
        assert result['code'] == 'NETWORK'
        job = next(job for job in store.refresh()['jobs'] if job['type'] == 'extract')
        assert job['state'] == 'retry' and job['dueAt'] == now[0] + 60_000 and job['attempt'] == 1
        assert store.state['facts'] == [] and all(registry.closed for registry in registries)
        assert await manager.close()
    asyncio.run(check())


def test_forgetting_during_extract_cancels_provider_and_fences_late_fact(tmp_path):
    async def check():
        writer = Writer(fact(), hold=asyncio.Event())
        manager, store, now, _ = await make(tmp_path, writer)
        await manager.archive(event())
        old_token = manager.capture_context()
        now[0] += 120_000
        task = asyncio.create_task(manager.process())
        try:
            await asyncio.wait_for(writer.started.wait(), 2)
            status = await manager.status()
            await manager.forget(['event_1'], expected_revision=status['revision'])
            result = await asyncio.wait_for(task, 2)
            assert result['code'] == 'MEMORY_STALE'
            assert store.refresh()['facts'] == [] and store.event('event_1') is None
            assert not manager.generation_current(old_token)
            assert writer.closed and await manager.close()
        finally:
            writer.hold.set()
            await finish_fixture_task(task)
            await manager.close()
    asyncio.run(check())


def test_failed_registry_cleanup_retains_actual_owner_and_worker_lease(tmp_path):
    async def check():
        writer = Writer(fact())
        manager, store, now, registries = await make(tmp_path, writer, cleanup_fail=True)
        await manager.archive(event())
        now[0] += 120_000
        with pytest.raises(MemoryError) as failure:
            await manager.process()
        assert failure.value.code == 'CLEANUP' and manager.halted
        assert registries[-1] in manager.retained_owners and manager._leases
        assert store.refresh()['facts'] == [] and not await manager.close()
        registries[-1].cleanup_fail = False
        assert await manager.close()
    asyncio.run(check())


def test_blocked_disk_task_is_owned_after_caller_cancellation(tmp_path):
    async def check():
        manager, store, _, _ = await make(tmp_path)
        entered, release = Event(), Event()
        original = store.archive
        def held(*args, **kwargs):
            entered.set()
            release.wait(3)
            return original(*args, **kwargs)
        store.archive = held
        task = asyncio.create_task(manager.archive(event()))
        try:
            await wait_until(entered.is_set)
            task.cancel()
            with pytest.raises(MemoryError) as failure:
                await asyncio.wait_for(task, 2)
            assert failure.value.code == 'CLEANUP' and manager.retained_owners
            assert not await manager.close()
            release.set()
            await wait_until(lambda: all(owner.done() for owner in manager.retained_owners
                                        if isinstance(owner, asyncio.Task)))
            assert await manager.close()
        finally:
            release.set()
            await finish_fixture_task(task)
            await manager.close()
    asyncio.run(check())


def test_empty_clear_preview_is_valid_and_idle_processing_preserves_review_revision(tmp_path):
    async def check():
        manager, store, _, _ = await make(tmp_path)
        preview = await manager.preview_delete([], clear=True)
        assert preview['counts'] == {'events': 0, 'facts': 0, 'episodes': 0, 'jobs': 0, 'vectors': 0}
        for _ in range(3):
            assert (await manager.process())['processed'] == 0
        assert store.refresh()['revision'] == preview['revision']
        old = manager.capture_context()
        cleared = await manager.forget([], clear=True, expected_revision=preview['revision'])
        assert cleared['success'] and not manager.generation_current(old) and manager.ready
        assert await manager.close()
    asyncio.run(check())


def test_delete_preview_counts_exact_supporting_facts_jobs_and_vectors(tmp_path):
    async def check():
        writer, embedding = Writer(fact()), Embedding()
        manager, store, now, _ = await make(tmp_path, writer, embedding)
        await manager.archive(event())
        await manager.archive(event('event_2', 'I enjoy puzzle games.', 1001))
        now[0] += 120_000
        assert (await manager.process())['processed'] == 2
        for _ in range(3):
            assert (result := await manager.process())['processed'] == 1, result
        await manager.rebuild()
        state = store.refresh()
        assert len(state['vectors']['items']) == 3
        preview = await manager.preview_delete(['event_1'])
        assert preview['counts'] == {'events': 1, 'facts': 1, 'episodes': 0, 'jobs': 4, 'vectors': 2}
        await manager.forget(['event_1'], expected_revision=preview['revision'])
        state = store.refresh()
        assert state['eventIds'] == ['event_2'] and state['facts'] == []
        assert len(state['jobs']) == 2 and len(state['vectors']['items']) == 1
        assert await manager.close()
    asyncio.run(check())


def test_conflicting_preview_cannot_delete_new_data_and_restores_new_context_epoch(tmp_path):
    async def check():
        manager, store, _, _ = await make(tmp_path)
        await manager.archive(event())
        preview = await manager.preview_delete(['event_1'])
        old = manager.capture_context()
        await manager.archive(event('event_2'))
        with pytest.raises(MemoryError) as failure:
            await manager.forget(['event_1'], expected_revision=preview['revision'])
        assert failure.value.code == 'CONFLICT'
        assert set(store.refresh()['eventIds']) == {'event_1', 'event_2'}
        assert manager.ready and not manager.generation_current(old)
        assert await manager.close()
    asyncio.run(check())


def test_reopening_same_persistent_generation_never_revives_previous_manager_context(tmp_path):
    async def check():
        first, _, _, _ = await make(tmp_path)
        token = first.capture_context()
        assert await first.close()
        second, _, _, _ = await make(tmp_path)
        assert second.generation == token.generation and not second.generation_current(token)
        assert await second.close()
    asyncio.run(check())


def test_future_delayed_extraction_does_not_mutate_idle_revision(tmp_path):
    async def check():
        manager, store, _, registries = await make(tmp_path, Writer(fact()))
        await manager.archive(event())
        preview = await manager.preview_delete(['event_1'])
        for _ in range(2):
            assert (await manager.process())['processed'] == 0
        assert store.refresh()['revision'] == preview['revision']
        assert all(registry.closed for registry in registries)
        await manager.forget(['event_1'], expected_revision=preview['revision'])
        assert store.event('event_1') is None and await manager.close()
    asyncio.run(check())


def test_explicit_close_retries_owned_native_handle_off_event_loop(tmp_path):
    async def check():
        manager, _, _, _ = await make(tmp_path)
        import threading
        thread = threading.get_ident()
        class Handle:
            attempts = 0
            closed = False
            def close(self):
                assert threading.get_ident() != thread
                self.attempts += 1
                if self.attempts == 1:
                    return False
                self.closed = True
                return True
        handle = Handle()
        manager._retain(handle)
        assert not await manager.close() and handle in manager.retained_owners
        assert await manager.close() and handle.closed and handle.attempts == 2
    asyncio.run(check())


def test_invalidation_during_disk_admission_fences_extraction_publication(tmp_path):
    async def check():
        manager, store, now, _ = await make(tmp_path, Writer(fact()))
        await manager.archive(event())
        now[0] += 120_000
        entered, release = Event(), Event()
        original = store.transact
        def held(callback, **kwargs):
            if callback.__name__ == 'publish':
                entered.set()
                release.wait(3)
            return original(callback, **kwargs)
        store.transact = held
        task = asyncio.create_task(manager.process())
        try:
            await wait_until(entered.is_set)
            manager.invalidate()
            release.set()
            result = await asyncio.wait_for(task, 2)
            assert result['code'] == 'MEMORY_STALE' and store.refresh()['facts'] == []
            assert await manager.close()
        finally:
            release.set()
            await finish_fixture_task(task)
            await manager.close()
    asyncio.run(check())


def test_explicit_manager_lock_recovery_keeps_live_owner_then_opens_checked_dead_store(tmp_path, monkeypatch):
    async def check():
        from amika.memory import store as store_module
        import os
        manager, store, _, _ = await make(tmp_path)
        lock = store.root / 'worker.lock'
        token = json.dumps({'format': 1, 'pid': os.getpid(), 'token': 'a' * 32}).encode()
        lock.write_bytes(token)
        with pytest.raises(MemoryError) as failure:
            await manager.recover_locks()
        assert failure.value.code == 'LOCK_BUSY' and lock.read_bytes() == token
        monkeypatch.setattr(store_module, '_process_is_dead', lambda pid: True)
        result = await manager.recover_locks()
        assert result['ready'] and result['recovered'] and not lock.exists()
        assert await manager.close()
    asyncio.run(check())


def test_successful_fallback_cannot_hide_retained_native_storage_owner(tmp_path):
    async def check():
        manager, store, _, _ = await make(tmp_path, embedding=Embedding())
        await manager.archive(event())
        await manager.process()
        class Handle:
            closed = False
            def close(self):
                self.closed = True
                return True
        handle = Handle()
        def failed_index(marker=None):
            store.retained_owners.append(handle)
            raise MemoryError('MEMORY_CORRUPT', retained_owners=(handle,))
        store.read_vectors = failed_index
        with pytest.raises(MemoryError) as failure:
            await manager.preview_delete(['event_1'])
        assert failure.value.code == 'CLEANUP' and manager.halted
        assert handle in manager.retained_owners and await manager.close()
    asyncio.run(check())


def test_cancelled_disk_callback_adopts_late_failed_handle_close(tmp_path):
    async def check():
        manager, store, _, _ = await make(tmp_path)
        entered, release = Event(), Event()

        class Handle:
            closed = False
            allow_close = False

            def close(self):
                self.closed = self.allow_close
                return self.closed

        handle = Handle()

        def failing_close():
            entered.set()
            assert release.wait(3)
            assert not handle.close()
            store.retained_owners.append(handle)
            raise MemoryError('MEMORY_STORAGE', retained_owners=(handle,))

        async def release_after_cancel():
            await asyncio.sleep(.01)
            release.set()

        task = asyncio.create_task(manager._disk(failing_close))
        unblock = None
        try:
            await wait_until(entered.is_set)
            task.cancel()
            unblock = asyncio.create_task(release_after_cancel())
            with pytest.raises(MemoryError) as failure:
                await asyncio.wait_for(task, 2)
            assert failure.value.code == 'CLEANUP' and manager.halted
            assert handle in store.retained_owners and handle in manager.retained_owners
            assert not await manager.close() and not handle.closed
            handle.allow_close = True
            assert await manager.close() and handle.closed
        finally:
            release.set()
            if unblock is not None:
                await finish_fixture_task(unblock)
            await finish_fixture_task(task)
            handle.allow_close = True
            await manager.close()
    asyncio.run(check())


@pytest.mark.parametrize('async_factory', [False, True])
@pytest.mark.parametrize('cleanup_fail', [False, True])
def test_cancelled_registry_acquisition_closes_late_sync_and_async_result(tmp_path, async_factory, cleanup_fail):
    async def check():
        manager, _, _, _ = await make(tmp_path)
        entered, release = Event(), Event()
        registry = Registry(cleanup_fail=cleanup_fail)

        def sync_factory():
            entered.set()
            assert release.wait(3)
            return registry

        async def coroutine_factory():
            entered.set()
            try:
                await wait_until(release.is_set)
            except asyncio.CancelledError:
                await wait_until(release.is_set)
            return registry

        async def release_after_cancel():
            await asyncio.sleep(.01)
            release.set()

        manager.registry_factory = coroutine_factory if async_factory else sync_factory
        signal = manager._new_signal(manager.capture_context(), None)
        task = asyncio.create_task(manager._registry(signal))
        unblock = None
        try:
            await wait_until(entered.is_set)
            task.cancel()
            unblock = asyncio.create_task(release_after_cancel())
            if cleanup_fail:
                with pytest.raises(MemoryError) as failure:
                    await asyncio.wait_for(task, 2)
                assert failure.value.code == 'CLEANUP' and manager.halted
                assert registry in manager.retained_owners and not registry.closed
                manager._signals.discard(signal)
                assert not await manager.close()
                registry.cleanup_fail = False
            else:
                with pytest.raises(asyncio.CancelledError):
                    await asyncio.wait_for(task, 2)
                assert registry.closed and not manager.retained_owners
                manager._signals.discard(signal)
            assert await manager.close() and registry.closed
        finally:
            release.set()
            if unblock is not None:
                await finish_fixture_task(unblock)
            await finish_fixture_task(task)
            registry.cleanup_fail = False
            manager._signals.discard(signal)
            await manager.close()
    asyncio.run(check())


@pytest.mark.parametrize('async_factory', [False, True])
def test_unsettled_registry_acquisition_stays_owned_until_late_result_closes(tmp_path, async_factory):
    async def check():
        manager, _, _, _ = await make(tmp_path)
        entered, release = Event(), Event()
        registry = Registry()

        def sync_factory():
            entered.set()
            assert release.wait(3)
            return registry

        async def coroutine_factory():
            entered.set()
            try:
                await wait_until(release.is_set)
            except asyncio.CancelledError:
                await wait_until(release.is_set)
            return registry

        manager.registry_factory = coroutine_factory if async_factory else sync_factory
        signal = manager._new_signal(manager.capture_context(), None)
        task = asyncio.create_task(manager._registry(signal))
        try:
            await wait_until(entered.is_set)
            task.cancel()
            with pytest.raises(MemoryError) as failure:
                await asyncio.wait_for(task, 2)
            assert failure.value.code == 'CLEANUP' and manager.retained_owners
            manager._signals.discard(signal)
            assert not await manager.close() and not registry.closed
            release.set()
            await wait_until(lambda: registry.closed)
            assert await manager.close()
        finally:
            release.set()
            await finish_fixture_task(task)
            manager._signals.discard(signal)
            await manager.close()
    asyncio.run(check())


@pytest.mark.parametrize('exit_fail', [False, True])
def test_cancelled_late_native_worker_lease_entry_keeps_explicit_exit_owner(tmp_path, exit_fail):
    async def check():
        manager, store, _, _ = await make(tmp_path)
        entered, release = Event(), Event()
        native = store.worker_lease()

        class Lease:
            exited = False
            fail = exit_fail

            def __enter__(self):
                result = native.__enter__()
                entered.set()
                assert release.wait(3)
                return result

            def __exit__(self, *args):
                if self.fail:
                    raise MemoryError('MEMORY_STORAGE')
                native.__exit__(*args)
                self.exited = True

        lease = Lease()
        store.worker_lease = lambda: lease

        async def release_after_cancel():
            await asyncio.sleep(.01)
            release.set()

        task = asyncio.create_task(manager.process())
        unblock = None
        try:
            await wait_until(entered.is_set)
            assert (store.root / 'worker.lock').is_file() and manager._leases
            task.cancel()
            unblock = asyncio.create_task(release_after_cancel())
            if exit_fail:
                with pytest.raises(MemoryError) as failure:
                    await asyncio.wait_for(task, 2)
                assert failure.value.code == 'CLEANUP' and manager.halted and manager._leases
                assert not await manager.close() and (store.root / 'worker.lock').is_file()
                lease.fail = False
            else:
                with pytest.raises(asyncio.CancelledError):
                    await asyncio.wait_for(task, 2)
                assert lease.exited and not (store.root / 'worker.lock').exists()
            assert await manager.close() and lease.exited and not manager._leases
            assert not (store.root / 'worker.lock').exists()
        finally:
            release.set()
            if unblock is not None:
                await finish_fixture_task(unblock)
            await finish_fixture_task(task)
            lease.fail = False
            await manager.close()
    asyncio.run(check())


def test_cancelled_worker_lease_cleanup_cannot_start_duplicate_native_exit(tmp_path):
    async def check():
        manager, store, _, _ = await make(tmp_path)
        entered, entry_release, exit_started, exit_release = Event(), Event(), Event(), Event()
        native = store.worker_lease()

        class Lease:
            attempts = 0
            exited = False

            def __enter__(self):
                result = native.__enter__()
                entered.set()
                assert entry_release.wait(3)
                return result

            def __exit__(self, *args):
                self.attempts += 1
                exit_started.set()
                assert exit_release.wait(3)
                native.__exit__(*args)
                self.exited = True

        lease = Lease()
        store.worker_lease = lambda: lease
        task = asyncio.create_task(manager.process())
        try:
            await wait_until(entered.is_set)
            manager.invalidate()
            entry_release.set()
            await wait_until(exit_started.is_set)
            task.cancel()
            with pytest.raises(MemoryError) as failure:
                await asyncio.wait_for(task, 2)
            assert failure.value.code == 'CLEANUP' and manager._leases
            assert not await manager.close() and lease.attempts == 1 and not lease.exited
            exit_release.set()
            await wait_until(lambda: lease.exited)
            assert await manager.close() and lease.attempts == 1
            assert not (store.root / 'worker.lock').exists()
        finally:
            entry_release.set()
            exit_release.set()
            await finish_fixture_task(task)
            await manager.close()
    asyncio.run(check())


@pytest.mark.parametrize('kind', ['disk', 'provider'])
def test_late_failed_owner_after_cleanup_timeout_is_adopted_during_close(tmp_path, kind):
    async def check():
        manager, store, _, _ = await make(tmp_path)
        manager.cleanup_timeout = .03
        entered, release = Event(), Event()

        class Handle:
            closed = False
            allow_close = False

            def close(self):
                self.closed = self.allow_close
                return self.closed

        class Response:
            closed = False
            allow_close = False

            async def aclose(self):
                if not self.allow_close:
                    raise ProviderCleanupError(self)
                self.closed = True

        handle = Handle() if kind == 'disk' else Response()
        signal = None

        def failed_disk():
            entered.set()
            assert release.wait(3)
            assert not handle.close()
            store.retained_owners.append(handle)
            raise MemoryError('MEMORY_STORAGE', retained_owners=(handle,))

        async def failed_provider():
            entered.set()
            try:
                await wait_until(release.is_set)
            except asyncio.CancelledError:
                await wait_until(release.is_set)
            raise ProviderCleanupError(handle)

        if kind == 'disk':
            task = asyncio.create_task(manager._disk(failed_disk))
        else:
            signal = manager._new_signal(manager.capture_context(), None)
            task = asyncio.create_task(manager._bounded(failed_provider(), signal, 2))
        try:
            await wait_until(entered.is_set)
            task.cancel()
            with pytest.raises(MemoryError) as failure:
                await asyncio.wait_for(task, 2)
            assert failure.value.code == 'CLEANUP' and manager.retained_owners
            if signal is not None:
                manager._signals.discard(signal)
            release.set()
            await wait_until(lambda: all(owner.done() for owner in manager.retained_owners
                                        if isinstance(owner, asyncio.Task)))
            assert not await manager.close() and not handle.closed
            assert handle in manager.retained_owners
            handle.allow_close = True
            assert await manager.close() and handle.closed
        finally:
            release.set()
            await finish_fixture_task(task)
            handle.allow_close = True
            if signal is not None:
                manager._signals.discard(signal)
            await manager.close()
    asyncio.run(check())


@pytest.mark.parametrize('async_factory', [False, True])
@pytest.mark.parametrize('cancelled', [False, True])
def test_registry_factory_native_owner_error_requires_explicit_cleanup(tmp_path, async_factory, cancelled):
    async def check():
        manager, _, _, _ = await make(tmp_path)
        entered, release = Event(), Event()

        class Handle:
            closed = False
            allow_close = False

            def close(self):
                self.closed = self.allow_close
                return self.closed

        handle = Handle()

        def sync_factory():
            entered.set()
            assert release.wait(3)
            raise MemoryError('MEMORY_STORAGE', retained_owners=(handle,))

        async def coroutine_factory():
            entered.set()
            try:
                await wait_until(release.is_set)
            except asyncio.CancelledError:
                await wait_until(release.is_set)
            raise MemoryError('MEMORY_STORAGE', retained_owners=(handle,))

        async def release_result():
            await asyncio.sleep(.01)
            release.set()

        manager.registry_factory = coroutine_factory if async_factory else sync_factory
        signal = manager._new_signal(manager.capture_context(), None)
        task = asyncio.create_task(manager._registry(signal))
        unblock = None
        try:
            await wait_until(entered.is_set)
            if cancelled:
                task.cancel()
            unblock = asyncio.create_task(release_result())
            with pytest.raises(MemoryError) as failure:
                await asyncio.wait_for(task, 2)
            assert failure.value.code == 'CLEANUP' and manager.halted
            assert handle in manager.retained_owners
            manager._signals.discard(signal)
            assert not await manager.close() and not handle.closed
            handle.allow_close = True
            assert await manager.close() and handle.closed
        finally:
            release.set()
            if unblock is not None:
                await finish_fixture_task(unblock)
            await finish_fixture_task(task)
            handle.allow_close = True
            manager._signals.discard(signal)
            await manager.close()
    asyncio.run(check())


def test_native_owner_raised_by_registry_cleanup_is_not_lost(tmp_path):
    async def check():
        manager, _, _, _ = await make(tmp_path)

        class Handle:
            closed = False
            allow_close = False

            def close(self):
                self.closed = self.allow_close
                return self.closed

        handle = Handle()

        class Cleanup:
            fail = True

            async def aclose(self):
                if self.fail:
                    raise MemoryError('MEMORY_STORAGE', retained_owners=(handle,))

        registry = Cleanup()
        with pytest.raises(MemoryError) as failure:
            await manager._close_owner(registry)
        assert failure.value.code == 'CLEANUP' and handle in manager.retained_owners
        assert not await manager.close()
        handle.allow_close, registry.fail = True, False
        assert await manager.close() and handle.closed
    asyncio.run(check())
