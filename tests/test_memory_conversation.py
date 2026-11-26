"""Shared recall, optional vector fallback and no stale lookup/cache publication."""

import asyncio
import json

import pytest

from amika.memory.conversation_memory import recall_conversation, render_conversation_memory
from amika.memory.errors import MemoryError
from test_memory_manager import Embedding, Registry, Writer, event, fact, finish_fixture_task, make


def test_keyword_bundle_is_shared_and_rendered_for_both_stages(tmp_path):
    async def check():
        manager, _, _, registries = await make(tmp_path)
        await manager.archive(event())
        bundle = await recall_conversation(manager, 'Hikari preference')
        assert manager.bundle_current(bundle) and bundle['events'][0]['id'] == 'event_1'
        assert 'Hikari' in render_conversation_memory(manager, bundle, 'surface')
        assert 'Hikari' in render_conversation_memory(manager, bundle, 'llm')
        same = await recall_conversation(manager, 'Different query', bundle=bundle)
        assert same is bundle and registries == []
        assert await manager.close()
    asyncio.run(check())


def test_embedded_recall_keyword_fallback_and_provider_revision_change(tmp_path):
    async def check():
        embedding = Embedding()
        manager, store, _, registries = await make(tmp_path, embedding=embedding)
        await manager.archive(event())
        assert (result := await manager.process())['processed'] == 1, result
        assert store.refresh()['vectors']['embeddingRevision'] == 'a' * 40
        bundle = await manager.query('Hikari')
        assert bundle['diagnostics']['fallbackReason'] is None and embedding.requests[-1]['taskType'] == 'query'
        assert manager.query_cache and all(registry.closed for registry in registries)
        embedding.revision = 'b' * 40
        previous = len(embedding.requests)
        fallback = await manager.query('Hikari')
        assert fallback['diagnostics']['fallbackReason'] == 'reindex_required'
        assert fallback['events'] and len(embedding.requests) == previous
        assert await manager.close()
    asyncio.run(check())


def test_query_deadline_cancels_embedding_and_returns_keyword_evidence(tmp_path):
    class SlowQuery(Embedding):
        async def embed(self, request):
            if request['taskType'] == 'document':
                return await super().embed(request)
            try:
                await asyncio.Future()
            finally:
                self.query_closed = True

    async def check():
        embedding = SlowQuery()
        manager, store, _, registries = await make(tmp_path, embedding=embedding)
        try:
            await manager.archive(event())
            assert (await manager.process())['processed'] == 1
            marker = store.refresh()['vectors']
            bundle = await manager.query('Hikari')
            assert bundle['diagnostics']['fallbackReason'] == 'timeout'
            assert bundle['diagnostics']['method'] == 'keyword'
            assert bundle['events'][0]['id'] == 'event_1' and manager.bundle_current(bundle)
            assert embedding.query_closed and all(registry.closed for registry in registries)
            assert not manager.query_cache and store.refresh()['vectors'] == marker
        finally:
            assert await manager.close()

    asyncio.run(check())


def test_corrupt_vector_fallback_never_blocks_keyword_recall_or_forgetting(tmp_path):
    async def check():
        embedding = Embedding()
        manager, store, _, _ = await make(tmp_path, embedding=embedding)
        await manager.archive(event())
        await manager.process()
        marker = store.refresh()['vectors']
        (store.root / marker['file']).write_bytes(b'corrupt')
        bundle = await manager.query('Hikari')
        assert bundle['events'] and bundle['diagnostics']['fallbackReason']
        status = await manager.status()
        await manager.forget(['event_1'], expected_revision=status['revision'])
        assert store.event('event_1') is None and not manager.bundle_current(bundle)
        assert render_conversation_memory(manager, bundle) == ''
        assert await manager.close()
    asyncio.run(check())


def test_query_cancelled_by_forget_has_no_late_result_or_cache(tmp_path):
    async def check():
        embedding = Embedding()
        manager, store, _, _ = await make(tmp_path, embedding=embedding)
        await manager.archive(event())
        await manager.process()
        embedding.hold = asyncio.Event()
        embedding.started.clear()
        task = asyncio.create_task(manager.query('Hikari'))
        try:
            await asyncio.wait_for(embedding.started.wait(), 2)
            status = await manager.status()
            await manager.forget(['event_1'], expected_revision=status['revision'])
            with pytest.raises(MemoryError) as failure:
                await asyncio.wait_for(task, 2)
            assert failure.value.code == 'MEMORY_STALE' and not manager.query_cache
            assert store.refresh()['eventIds'] == [] and await manager.close()
        finally:
            embedding.hold.set()
            await finish_fixture_task(task)
            await manager.close()
    asyncio.run(check())


def test_query_provider_cleanup_failure_cannot_publish_bundle_or_cache(tmp_path):
    async def check():
        embedding = Embedding()
        manager, _, _, registries = await make(tmp_path, embedding=embedding)
        await manager.archive(event())
        await manager.process()
        manager.registry_factory = lambda: Registry(embedding=embedding, cleanup_fail=True)
        with pytest.raises(MemoryError) as failure:
            await manager.query('Hikari')
        assert failure.value.code == 'CLEANUP' and not manager.query_cache and manager.halted
        assert not await manager.close()
        for owner in manager.retained_owners:
            if isinstance(owner, Registry):
                owner.cleanup_fail = False
        assert await manager.close()
        assert registries[0].closed
    asyncio.run(check())


def test_one_writer_batch_archives_only_real_source_data_without_native_private_fields(tmp_path):
    async def check():
        writer = Writer(fact())
        manager, _, now, _ = await make(tmp_path, writer)
        await manager.archive(event())
        now[0] += 120_000
        await manager.process()
        supplied = json.loads(writer.requests[0]['messages'][1]['content'])
        assert set(supplied) == {'events', 'existingFacts'}
        assert set(supplied['events'][0]) == {'id', 'origin', 'timestamp', 'speakers'}
        assert 'turnId' not in writer.requests[0]['messages'][1]['content']
        assert supplied['events'][0]['speakers']['user'] == 'I prefer Hikari.'
        assert await manager.close()
    asyncio.run(check())


def test_manager_close_waits_for_query_registry_cleanup_and_no_cache_publication(tmp_path):
    async def check():
        embedding = Embedding()
        manager, _, _, _ = await make(tmp_path, embedding=embedding)
        await manager.archive(event())
        await manager.process()
        release = asyncio.Event()
        registry = Registry(embedding=embedding, cleanup_hold=release)
        manager.registry_factory = lambda: registry
        manager.cleanup_timeout = 1
        task = asyncio.create_task(manager.query('Hikari'))
        try:
            await asyncio.wait_for(registry.close_started.wait(), 2)
            assert not manager.query_cache and not await manager.close()
            assert not task.done() and not registry.closed
            release.set()
            with pytest.raises(MemoryError):
                await asyncio.wait_for(task, 2)
            assert registry.closed and not manager.query_cache and await manager.close()
        finally:
            release.set()
            await finish_fixture_task(task)
            await manager.close()
    asyncio.run(check())
