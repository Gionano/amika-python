"""Opt-in native memory operations with retained async and disk ownership."""

import asyncio
from collections import OrderedDict
from collections.abc import Mapping
from copy import deepcopy
from dataclasses import dataclass
import hashlib
import inspect
import json
import math
import threading
import time
from uuid import uuid4

from amika.core.files import _process_is_dead
from amika.providers.errors import ProviderCleanupError
from .errors import MemoryError
from .evidence import WRITER_PROMPT, parse_writer_result, publish_fact, validate_fact
from . import jobs
from .retrieval import documents, embedding_documents, normalized_vector, resolve_query, retrieve, render_bundle


@dataclass(frozen=True)
class MemoryContext:
    generation: str
    epoch: int
    owner: str = ''


class _Signal:
    def __init__(self, manager, context, external=None):
        self.manager, self.context, self.external = manager, context, external
        self.cancelled = threading.Event()

    def cancel(self):
        self.cancelled.set()

    def is_set(self):
        return (self.cancelled.is_set() or self.external is not None and self.external.is_set()
                or not self.manager.generation_current(self.context))

    async def wait(self):
        while not self.is_set():
            await asyncio.sleep(.005)


class _RegistryAcquisition:
    """Own the factory task and any registry returned after its caller retires."""

    def __init__(self, manager, factory):
        self.manager, self.factory = manager, factory
        self.closed = self.abandoned = False
        self.async_task = None
        self.task = asyncio.create_task(self._acquire())

    async def _acquire(self):
        registry = await asyncio.to_thread(self.factory)
        if inspect.isawaitable(registry):
            self.async_task = asyncio.ensure_future(registry)
            if self.abandoned:
                self.async_task.cancel()
            registry = await self.async_task
        return registry

    async def aclose(self):
        if self.closed:
            return
        self.abandoned = True
        if self.async_task is not None and not self.async_task.done():
            self.async_task.cancel()
        try:
            registry = await asyncio.shield(self.task)
        except asyncio.CancelledError:
            if not self.task.done():
                raise
            if not self.task.cancelled():
                await self.manager._close_owner(self.task.result())
        except ProviderCleanupError as error:
            await self.manager._close_owner(error.owner)
        except Exception as error:
            if self.manager._adopt_storage_owners(error):
                raise MemoryError('CLEANUP') from None
        else:
            await self.manager._close_owner(registry)
        self.closed = True


class _WorkerLeaseOwner:
    """Register before entry and serialize the actual thread performing lease exit."""

    def __init__(self, manager, lease):
        self.manager, self.lease = manager, lease
        self.entered = self.closed = False
        self.exit_task = None

    def __enter__(self):
        try:
            result = self.lease.__enter__()
        except BaseException:
            self.closed = True
            raise
        self.entered = True
        return result

    def _exit(self):
        self.lease.__exit__(None, None, None)
        self.closed = True

    async def aclose(self):
        if self.closed:
            return
        if not self.entered:
            raise MemoryError('CLEANUP')
        if self.exit_task is None or (self.exit_task.done() and self.exit_task.exception() is not None):
            self.exit_task = asyncio.create_task(asyncio.to_thread(self._exit))
        try:
            await asyncio.shield(self.exit_task)
        except BaseException as error:
            self.manager._adopt_storage_owners(error)
            raise
        if self.manager._adopt_storage_owners():
            raise MemoryError('CLEANUP')


def _json(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(',', ':'))


def _plain(value):
    if isinstance(value, Mapping):
        return {key: _plain(item) for key, item in value.items()}
    if isinstance(value, (tuple, list)):
        return [_plain(item) for item in value]
    return value


class MemoryManager:
    def __init__(self, store, registry_factory=None, *, now=None, job_timeout=30.,
                 query_timeout=.3, cleanup_timeout=1., minimum_similarity=.5, managed_embedding=None):
        self.store, self.registry_factory = store, registry_factory or (lambda: None)
        self._managed_embedding = managed_embedding
        if (any(type(value) not in (int, float) or not math.isfinite(value) or value <= 0
                for value in (job_timeout, query_timeout, cleanup_timeout))
                or type(minimum_similarity) not in (int, float) or not math.isfinite(minimum_similarity)
                or not 0 <= minimum_similarity <= 1):
            raise MemoryError('INVALID_MEMORY', 400)
        self.now = now or (lambda: time.time() * 1000)
        self.job_timeout, self.query_timeout, self.cleanup_timeout = job_timeout, query_timeout, cleanup_timeout
        self.minimum_similarity = minimum_similarity
        self._state = None
        self._generation = None
        self._epoch = 0
        self._context_owner = uuid4().hex
        self._guard = threading.RLock()
        self._signals = set()
        self._disk_tasks = set()
        self._process_lock = asyncio.Lock()
        self._leases = []
        self._cleanup_tasks = {}
        self.retained_owners = []
        self.query_cache = OrderedDict()
        self.storage_error = None
        self.last_retrieval = None
        self.halted = self.closed = False

    @property
    def generation(self):
        with self._guard:
            return self._generation

    @property
    def ready(self):
        return self.capture_context() is not None and not self.halted

    def capture_context(self):
        with self._guard:
            return MemoryContext(self._generation, self._epoch, self._context_owner) if self._generation is not None and not self.closed and not self.halted else None

    def generation_current(self, context):
        with self._guard:
            return (type(context) is MemoryContext and not self.closed and not self.halted
                    and context.generation == self._generation and context.epoch == self._epoch
                    and context.owner == self._context_owner)

    def bundle_current(self, bundle):
        return (isinstance(bundle, Mapping) and self.generation_current(bundle.get('_context'))
                and bundle.get('generation') == self.generation)

    def invalidate(self):
        """Called from any thread before disabling memory or starting deletion."""
        with self._guard:
            self._generation = None
            self._epoch += 1
            for signal in tuple(self._signals):
                signal.cancel()
            self.query_cache.clear()

    def _publish_state(self, state, *, epoch=None, force=False):
        published = deepcopy(state)
        with self._guard:
            if self.closed or epoch is not None and epoch != self._epoch:
                return
            previous = self._state
            self._state = published
            if force or self._generation is not None:
                self._generation = state['generation']
            if previous is not None and (previous['generation'], previous['revision']) != (state['generation'], state['revision']):
                self.query_cache.clear()

    def _retain(self, owner):
        if not any(item is owner for item in self.retained_owners):
            self.retained_owners.append(owner)
        self.halted = True
        self.invalidate()

    def _adopt_storage_owners(self, error=None):
        owners = [owner for owner in getattr(self.store, 'retained_owners', ())
                  if getattr(owner, 'closed', None) is not True]
        for owner in getattr(error, 'retained_owners', ()):
            if (getattr(owner, 'closed', None) is not True
                    and not any(owner is previous for previous in owners)):
                owners.append(owner)
        if isinstance(error, ProviderCleanupError) and not any(error.owner is owner for owner in owners):
            owners.append(error.owner)
        for owner in owners:
            self._retain(owner)
        return bool(owners)

    async def _disk(self, callback, *args, **kwargs):
        if self.halted:
            raise MemoryError('CLEANUP')
        task = asyncio.create_task(asyncio.to_thread(callback, *args, **kwargs))
        self._disk_tasks.add(task)
        try:
            result = await asyncio.shield(task)
            if self._adopt_storage_owners():
                raise MemoryError('CLEANUP')
            return result
        except asyncio.CancelledError:
            settled, _ = await asyncio.wait((task,), timeout=self.cleanup_timeout)
            if not settled:
                self._retain(task)
                raise MemoryError('CLEANUP') from None
            # The completed thread may still have failed native cleanup after cancellation.
            error = task.exception() if not task.cancelled() else None
            if self._adopt_storage_owners(error):
                raise MemoryError('CLEANUP') from None
            raise
        except BaseException as error:
            if self._adopt_storage_owners(error):
                raise MemoryError('CLEANUP') from None
            raise
        finally:
            if task.done():
                self._disk_tasks.discard(task)

    async def _refresh(self, *, context=None):
        state = await self._disk(self.store.refresh)
        self._publish_state(state, epoch=context.epoch if context else None)
        if context is not None and not self.generation_current(context):
            raise MemoryError('MEMORY_STALE', 409)
        return state

    def _new_signal(self, context, external):
        if not self.generation_current(context):
            raise MemoryError('MEMORY_STALE', 409)
        signal = _Signal(self, context, external)
        with self._guard:
            self._signals.add(signal)
        return signal

    def _check(self, signal):
        if signal.external is not None and signal.external.is_set():
            raise MemoryError('ABORTED', 499)
        if signal.is_set():
            raise MemoryError('MEMORY_STALE', 409)

    async def _bounded(self, awaitable, signal, timeout):
        task = asyncio.ensure_future(awaitable)
        aborted = asyncio.create_task(signal.wait())
        deadline = time.monotonic() + timeout
        try:
            self._check(signal)
            done, _ = await asyncio.wait((task, aborted), timeout=max(0, deadline - time.monotonic()),
                                          return_when=asyncio.FIRST_COMPLETED)
            self._check(signal)
            if task not in done or time.monotonic() >= deadline:
                raise MemoryError('TIMEOUT', 504)
            return await task
        finally:
            aborted.cancel()
            if not task.done():
                task.cancel()
                settled, _ = await asyncio.wait((task,), timeout=self.cleanup_timeout)
                if not settled:
                    self._retain(task)
                    raise MemoryError('CLEANUP')
            if task.done() and not task.cancelled():
                error = task.exception()
                if self._adopt_storage_owners(error):
                    raise MemoryError('CLEANUP') from None

    async def _close_owner(self, owner):
        if owner is None or not hasattr(owner, 'aclose'):
            return
        task = self._cleanup_tasks.get(id(owner))
        if task is None or task.done():
            task = asyncio.create_task(owner.aclose())
            self._cleanup_tasks[id(owner)] = task
        try:
            done, _ = await asyncio.wait((task,), timeout=self.cleanup_timeout)
            if not done:
                self._retain(task)
                self._retain(owner)
                raise MemoryError('CLEANUP')
            await task
            self._cleanup_tasks.pop(id(owner), None)
            if self._adopt_storage_owners():
                raise MemoryError('CLEANUP')
        except BaseException as error:
            self._adopt_storage_owners(error)
            self._retain(owner)
            raise MemoryError('CLEANUP') from None

    async def _registry(self, signal):
        self._check(signal)
        acquisition = _RegistryAcquisition(self, self.registry_factory)
        try:
            registry = await self._bounded(asyncio.shield(acquisition.task), signal, self.job_timeout)
            self._check(signal)
            return registry
        except BaseException:
            await self._close_owner(acquisition)
            raise

    async def open(self):
        if self.closed or self.halted:
            raise MemoryError('CLEANUP' if self.halted else 'MEMORY_STALE')
        state = await self._disk(self.store.open)
        self._publish_state(state, force=True)
        self.storage_error = None
        return await self.status(refresh=False)

    async def status(self, *, refresh=True, include_records=True):
        if self._state is None:
            return {'ready': False, 'version': 2, 'counts': {'events': 0, 'facts': 0, 'episodes': 0, 'jobs': 0},
                    'code': self.storage_error, 'retention': 'until_deleted'}
        state = await self._refresh() if refresh and not self.halted else deepcopy(self._state)
        result = {'ready': self.ready, 'version': 2, 'revision': state['revision'],
            'generation': state['generation'], 'lastSeen': state.get('lastSeen'), 'retention': 'until_deleted',
            'counts': {key: len(state['eventIds' if key == 'events' else key]) for key in ('events', 'facts', 'episodes', 'jobs')},
            'jobs': {key: sum(job.get('state') == key for job in state['jobs'])
                     for key in ('queued', 'running', 'retry', 'complete', 'failed')},
            'embedding': ({key: state['vectors'].get(key) for key in
                          ('model', 'dimensions', 'embeddingRevision')} if state.get('vectors') else None),
            'code': 'CLEANUP' if self.halted else self.storage_error}
        if include_records:
            events = await self._events(state) if not self.halted else {}
            result.update(events=list(events.values())[-100:], facts=deepcopy(state['facts'][-100:]),
                          episodes=deepcopy(state['episodes'][-100:]), recordsJobs=deepcopy(state['jobs'][-100:]))
        return result

    async def archive(self, event, *, context=None, cancel_event=None):
        context = context or self.capture_context()
        signal = self._new_signal(context, cancel_event)
        try:
            self._check(signal)
            def save():
                self._check(signal)
                return self.store.archive(_plain(event), expected_generation=context.generation)
            result = await self._disk(save)
            self._check(signal)
            await self._refresh(context=context)
            return result
        finally:
            self._signals.discard(signal)

    async def forget(self, ids, *, expected_revision, clear=False, kind='event'):
        self.invalidate()
        epoch = self._epoch
        try:
            result = await self._disk(self.store.forget, ids, expected_revision=expected_revision, clear=clear, kind=kind)
        except MemoryError as error:
            if error.code in ('CONFLICT', 'NOT_FOUND', 'INVALID_MEMORY'):
                state = await self._disk(self.store.refresh)
                self._publish_state(state, epoch=epoch, force=True)
            raise
        state = await self._disk(self.store.refresh)
        self._publish_state(state, epoch=epoch, force=True)
        self.storage_error = None
        return result

    async def preview_delete(self, ids, *, clear=False, kind='event'):
        def preview():
            if type(clear) is not bool:
                raise MemoryError('INVALID_MEMORY', 400)
            state = self.store.refresh()
            impact = ({'kind': 'clear', 'ids': [], 'revision': state['revision'],
                'eventIds': list(state['eventIds']), 'factIds': [row['id'] for row in state['facts']],
                'episodeIds': [row['id'] for row in state['episodes']],
                'eventCount': len(state['eventIds']), 'factCount': len(state['facts']),
                'episodeCount': len(state['episodes'])} if clear else self.store.preview_delete(ids, kind=kind))
            if impact['revision'] != state['revision']:
                raise MemoryError('CONFLICT', 409)
            event_ids = set(impact['eventIds'])
            deleted = ({'event:' + value for value in event_ids}
                | {'fact:' + value for value in impact['factIds']}
                | {'episode:' + value for value in impact['episodeIds']})
            affected_jobs = [job for job in state['jobs'] if clear or job['type'] == 'reindex'
                or event_ids.intersection(job.get('sourceIds', ()))
                or deleted.intersection(job.get('documentIds', ()))]
            marker = state.get('vectors')
            vectors = marker.get('items', ()) if marker else ()
            damaged = False
            if marker and not clear:
                try:
                    self.store.read_vectors(marker)
                except MemoryError:
                    damaged = True
            affected_vectors = [row for row in vectors if clear or damaged or row['parentId'] in deleted]
            return {**impact, 'counts': {'events': len(impact['eventIds']), 'facts': len(impact['factIds']),
                'episodes': len(impact['episodeIds']), 'jobs': len(affected_jobs), 'vectors': len(affected_vectors)},
                'vectorsRebuildable': True, 'corruptVectors': damaged}
        return await self._disk(preview)

    async def import_legacy(self, selected_path, *, expected_revision=None):
        result = await self._disk(self.store.import_legacy, selected_path, expected_revision=expected_revision)
        await self._refresh()
        return result

    async def recover_locks(self):
        """Explicit native recovery never reclaims live or unverifiable writers."""
        if self.closed or self.halted:
            raise MemoryError('CLEANUP' if self.halted else 'MEMORY_STALE', 409)
        if self._process_lock.locked() or self._signals:
            raise MemoryError('LOCK_BUSY', 409)
        def recover():
            self.store.recover_lock()
            self.store.recover_worker_lock()
        await self._disk(recover)
        return {**await self.open(), 'recovered': True}

    async def retry(self, ids=(), *, expected_revision=None):
        context = self.capture_context()
        if context is None:
            raise MemoryError('MEMORY_STALE', 409)
        result = await self._disk(self.store.transact,
            lambda state: jobs.retry_jobs(state, ids, self.now()), expected_revision=expected_revision,
            expected_generation=context.generation)
        await self._refresh(context=context)
        return {'retried': result}

    async def rebuild(self, *, expected_revision=None):
        context = self.capture_context()
        if context is None:
            raise MemoryError('MEMORY_STALE', 409)
        result = await self._disk(self.store.transact, lambda state: jobs.rebuild_job(state, self.now()),
            expected_revision=expected_revision, expected_generation=context.generation)
        self.query_cache.clear()
        await self._refresh(context=context)
        return result

    async def _events(self, state):
        def load():
            return {event_id: event for event_id in state['eventIds']
                    if (event := self.store.event(event_id)) is not None}
        return await self._disk(load)

    async def _identity(self, provider, signal, timeout):
        if provider is None or not hasattr(provider, 'embedding_identity'):
            return None
        value = provider.embedding_identity({'cancel_event': signal})
        value = await self._bounded(value, signal, timeout) if inspect.isawaitable(value) else value
        if (not isinstance(value, Mapping) or type(value.get('model')) is not str or not value['model']
                or type(value.get('dimension')) is not int or value['dimension'] <= 0
                or type(value.get('embeddingRevision')) is not str or not value['embeddingRevision']
                or type(value.get('providerFingerprint')) is not str or not value['providerFingerprint']):
            raise MemoryError('INVALID_EMBEDDING', 400)
        return dict(value)

    @staticmethod
    def _matches(marker, identity):
        return bool(marker and identity and marker.get('model') == identity['model']
            and marker.get('dimensions') == identity['dimension']
            and marker.get('embeddingRevision') == identity['embeddingRevision']
            and marker.get('providerFingerprint') == identity['providerFingerprint'])

    def _embedding_provider(self, registry):
        configured = registry.get('memoryEmbedding') if registry else None
        if configured is None and self._managed_embedding is not None:
            return self._managed_embedding()
        return configured

    async def query(self, query, *, history=(), cancel_event=None):
        try:
            if (type(query) is not str or '\0' in query or len(query.encode('utf-16-le')) // 2 > 65536
                    or not isinstance(history, (list, tuple)) or len(history) > 256):
                raise ValueError()
        except (UnicodeError, ValueError):
            raise MemoryError('INVALID_MEMORY', 400) from None
        context = self.capture_context()
        signal = self._new_signal(context, cancel_event)
        registry = None
        vector, indexed = None, None
        pending_cache = None
        fallback = 'index_pending'
        try:
            state = await self._refresh(context=context)
            events = await self._events(state)
            self._check(signal)
            resolved = resolve_query(query, history)
            if state.get('vectors') and resolved.strip():
                try:
                    indexed = await self._disk(self.store.read_vectors, state['vectors'])
                    registry = await self._registry(signal)
                    provider = self._embedding_provider(registry)
                    identity = await self._identity(provider, signal, self.query_timeout)
                    if not self._matches(state['vectors'], identity):
                        fallback = 'reindex_required' if identity else 'embedding_unavailable'
                    else:
                        key = hashlib.sha256((context.generation + ':' + str(context.epoch) + ':'
                            + _json(identity) + ':' + resolved.casefold()).encode('utf-8')).hexdigest()
                        with self._guard:
                            cached = self.query_cache.get(key)
                        if cached and self.now() - cached['cachedAt'] < 1_800_000:
                            vector = cached['vector']
                        else:
                            result = await self._bounded(provider.embed({'texts': [resolved], 'taskType': 'query',
                                'cancel_event': signal}), signal, self.query_timeout)
                            if (not isinstance(result, Mapping) or result.get('model') != identity['model']
                                    or result.get('dimensions') != identity['dimension']
                                    or result.get('revision') != identity['embeddingRevision']
                                    or len(result.get('vectors', ())) != 1):
                                raise MemoryError('REINDEX_REQUIRED', 409)
                            vector = normalized_vector(result['vectors'][0], identity['dimension'])
                            # Identity/revision must still match after the actual provider pull.
                            latest = await self._identity(provider, signal, self.query_timeout)
                            if latest != identity:
                                raise MemoryError('REINDEX_REQUIRED', 409)
                            self._check(signal)
                            pending_cache = key, {'vector': vector, 'cachedAt': self.now()}
                        fallback = None
                except BaseException as error:
                    if isinstance(error, asyncio.CancelledError):
                        raise
                    code = jobs.error_code(error)
                    self._check(signal)
                    if code == 'CLEANUP':
                        raise MemoryError('CLEANUP') from None
                    if isinstance(error, ProviderCleanupError):
                        self._retain(error.owner)
                        raise MemoryError('CLEANUP') from None
                    vector = indexed = None
                    fallback = 'reindex_required' if code == 'REINDEX_REQUIRED' else code.lower()
            result = retrieve(state, events, query, history=history, vectors=indexed, query_vector=vector,
                              minimum_similarity=self.minimum_similarity)
            result['diagnostics']['fallbackReason'] = fallback
        finally:
            try:
                await self._close_owner(registry)
            finally:
                self._signals.discard(signal)
        self._check(signal)
        await self._refresh(context=context)
        with self._guard:
            self._check(signal)
            if pending_cache is not None:
                self.query_cache[pending_cache[0]] = pending_cache[1]
                while len(self.query_cache) > 128:
                    self.query_cache.popitem(last=False)
            result['_context'] = context
            self.last_retrieval = deepcopy(result['diagnostics'])
        return result

    def render(self, bundle, budget_chars=3600):
        return render_bundle(bundle, budget_chars=budget_chars) if self.bundle_current(bundle) else ''

    async def _writer_text(self, provider, request, signal):
        iterator = provider.stream(request).__aiter__()
        output, size = [], 0
        deadline = time.monotonic() + self.job_timeout
        try:
            while True:
                try:
                    event = await self._bounded(anext(iterator), signal, max(.001, deadline - time.monotonic()))
                except StopAsyncIteration:
                    break
                if event.get('type') == 'text' and type(event.get('delta')) is str:
                    size += len(event['delta'].encode('utf-8'))
                    if size > 256 * 1024:
                        raise MemoryError('INVALID_EVIDENCE', 400)
                    output.append(event['delta'])
                elif event.get('type') != 'done':
                    raise MemoryError('INVALID_EVIDENCE', 400)
            return ''.join(output)
        finally:
            await self._close_owner(iterator)

    async def _extract(self, selected, context, signal, registry):
        state = await self._refresh(context=context)
        events = await self._events(state)
        ids = list(dict.fromkeys(event_id for job in selected for event_id in job.get('sourceIds', ())))
        sources = {event_id: events[event_id] for event_id in ids if event_id in events}
        if not sources or not any(event['userText'] for event in sources.values()):
            return []
        if len(sources) > 8:
            raise MemoryError('INVALID_MEMORY', 400)
        provider = registry.get('memoryWriter') if registry else None
        if provider is None:
            raise MemoryError('UNCONFIGURED', 400)
        existing = state['facts']
        body = {'events': [{'id': event['id'], 'origin': event['origin'], 'timestamp': event['timestamp'],
                 'speakers': {'user': event['userText'], 'assistant': event['assistantText']}}
                for event in sources.values()],
                'existingFacts': [{key: fact.get(key) for key in ('id', 'subject', 'predicate', 'value', 'status')}
                                  for fact in existing if fact.get('status') not in ('superseded', 'assistant_claim')]}
        encoded = _json(body)
        if len(encoded.encode('utf-8')) > 4 * 1024 * 1024:
            raise MemoryError('INVALID_MEMORY', 400)
        text = await self._writer_text(provider, {'messages': [{'role': 'system', 'content': WRITER_PROMPT},
            {'role': 'user', 'content': encoded}], 'json': True, 'temperature': 0,
            'maxTokens': 4096, 'cancel_event': signal}, signal)
        rows = parse_writer_result(text)
        accepted, rejected = [], False
        for row in rows:
            try:
                accepted.append(validate_fact(row, sources, existing))
            except MemoryError:
                rejected = True
        self._check(signal)
        # Registry cleanup must finish before any extraction publication.
        return accepted, rejected

    async def _publish_facts(self, accepted, context, signal):
        def publish(state):
            self._check(signal)
            for fact in sorted(accepted, key=lambda value: (value['timestamp'], value.get('sequence', 0))):
                if any(event_id not in state['eventIds'] for event_id in fact['sourceIds']):
                    raise MemoryError('MEMORY_STALE', 409)
                published = publish_fact(state, deepcopy(fact))
                if not any(job.get('type') == 'embed' and 'fact:' + published['id'] in job.get('documentIds', ())
                           and job.get('state') not in ('complete', 'failed') for job in state['jobs']):
                    state['jobs'].append({'id': 'job_' + uuid4().hex, 'type': 'embed',
                        'sourceIds': list(published['sourceIds']), 'documentIds': ['fact:' + published['id']],
                        'state': 'queued', 'attempt': 0, 'dueAt': self.now(), 'createdAt': self.now(),
                        'generation': state['generation']})
            self._project_profile(state)
            self._check(signal)
        self._check(signal)
        await self._disk(self.store.transact, publish, expected_generation=context.generation)

    @staticmethod
    def _project_profile(state):
        for field, predicates in (('userName', ('name', 'user_name')), ('nickname', ('nickname',))):
            candidates = [fact for fact in state['facts'] if fact.get('subject', '').casefold() == 'user'
                and fact.get('predicate', '').casefold().replace(' ', '_').replace('-', '_') in predicates
                and fact.get('status') in ('active', 'legacy')]
            candidates.sort(key=lambda fact: (fact.get('status') == 'active', fact['timestamp'], fact.get('sequence', 0)), reverse=True)
            state['profile'][field] = candidates[0]['value'] if candidates else 'sayang' if field == 'nickname' else ''
        state['profile']['legacy'] = any(fact.get('origin') == 'legacy' and fact.get('category') == 'profile'
                                       for fact in state['facts'])

    async def _embed(self, job, context, signal, provider):
        state = await self._refresh(context=context)
        events = await self._events(state)
        identity = await self._identity(provider, signal, self.job_timeout)
        if identity is None:
            raise MemoryError('UNCONFIGURED', 400)
        if state.get('vectors') and not self._matches(state['vectors'], identity) and job['type'] != 'reindex':
            raise MemoryError('REINDEX_REQUIRED', 409)
        chunks = embedding_documents(documents(state, events))
        if job['type'] != 'reindex':
            chunks = [row for row in chunks if row['parentId'] in job.get('documentIds', ())
                or not job.get('documentIds') and row['parentId'] in ['event:' + event_id for event_id in job['sourceIds']]]
        rows = []
        for index in range(0, len(chunks), 8):
            batch = chunks[index:index + 8]
            result = await self._bounded(provider.embed({'texts': [row['text'] for row in batch],
                'taskType': 'document', 'cancel_event': signal}), signal, self.job_timeout)
            if (not isinstance(result, Mapping) or result.get('model') != identity['model']
                    or result.get('dimensions') != identity['dimension']
                    or result.get('revision') != identity['embeddingRevision']
                    or len(result.get('vectors', ())) != len(batch)):
                raise MemoryError('INVALID_EMBEDDING', 400)
            if await self._identity(provider, signal, self.job_timeout) != identity:
                raise MemoryError('REINDEX_REQUIRED', 409)
            rows.extend({key: row[key] for key in ('id', 'parentId', 'hash')}
                        | {'vector': normalized_vector(vector, identity['dimension'])}
                        for row, vector in zip(batch, result['vectors'], strict=True))
        self._check(signal)
        return rows, identity, chunks

    async def _publish_embeddings(self, job, context, signal, rows, identity, chunks):
        def publish(state):
            self._check(signal)
            current_events = {event_id: event for event_id in state['eventIds']
                              if (event := self.store.event(event_id)) is not None}
            expected = {row['id']: row['hash'] for row in embedding_documents(documents(state, current_events))}
            if any(expected.get(row['id']) != row['hash'] for row in chunks):
                raise MemoryError('MEMORY_STALE', 409)
            marker = state.get('vectors')
            if marker and not self._matches(marker, identity) and job['type'] != 'reindex':
                raise MemoryError('REINDEX_REQUIRED', 409)
            previous = []
            if self._matches(marker, identity) and job['type'] != 'reindex':
                incoming = {row['id'] for row in rows}
                previous = [row for row in self.store.read_vectors(marker)
                            if expected.get(row['id']) == row['hash'] and row['id'] not in incoming]
            self._check(signal)
            self.store.publish_vectors(state, previous + rows,
                {'model': identity['model'], 'dimensions': identity['dimension'],
                 'embeddingRevision': identity['embeddingRevision'],
                 'providerFingerprint': identity['providerFingerprint']})
            self._check(signal)
        self._check(signal)
        await self._disk(self.store.transact, publish, expected_generation=context.generation)

    async def process(self, *, cancel_event=None):
        if self.closed or self.halted or self._process_lock.locked():
            return {'processed': 0, 'busy': self._process_lock.locked(), 'code': 'CLEANUP' if self.halted else None}
        async with self._process_lock:
            context = self.capture_context()
            signal = self._new_signal(context, cancel_event)
            lease, selected, registry, result = None, [], None, None
            try:
                lease = _WorkerLeaseOwner(self, self.store.worker_lease())
                self._leases.append(lease)
                await self._disk(lease.__enter__)
                state = await self._refresh(context=context)
                def recoverable():
                    candidate = deepcopy(state)
                    return jobs.recover_jobs(candidate, self.now(), _process_is_dead)
                if await self._disk(recoverable):
                    await self._disk(self.store.transact,
                        lambda current: jobs.recover_jobs(current, self.now(), _process_is_dead),
                        expected_generation=context.generation, expected_revision=state['revision'])
                    state = await self._refresh(context=context)
                registry = await self._registry(signal)
                writer = registry.get('memoryWriter') if registry else None
                embedding = self._embedding_provider(registry)
                selected = jobs.eligible_jobs(state, self.now(), writer_ready=writer is not None,
                                              embedding_ready=embedding is not None)
                if not selected:
                    return {'processed': 0, 'busy': False, 'code': None}
                selected = await self._disk(self.store.transact,
                    lambda current: jobs.claim_jobs(current, selected, self.now()),
                    expected_generation=context.generation)
                if selected[0]['type'] == 'extract':
                    extraction = await self._extract(selected, context, signal, registry)
                    result = ('extract', extraction if extraction else ([], False))
                else:
                    result = ('embed', await self._embed(selected[0], context, signal, embedding))
                await self._close_owner(registry)
                registry = None
                self._check(signal)
                if result[0] == 'extract':
                    accepted, rejected = result[1]
                    await self._publish_facts(accepted, context, signal)
                    if rejected:
                        raise MemoryError('INVALID_EVIDENCE', 400)
                else:
                    await self._publish_embeddings(selected[0], context, signal, *result[1])
                self._check(signal)
                await self._disk(self.store.transact, lambda state: jobs.complete_jobs(state, selected, self.now()),
                                 expected_generation=context.generation)
                await self._refresh(context=context)
                self.storage_error = None
                return {'processed': len(selected), 'busy': False, 'code': None}
            except BaseException as error:
                code = jobs.error_code(error)
                if isinstance(error, ProviderCleanupError):
                    self._retain(error.owner)
                    code = 'CLEANUP'
                if isinstance(error, asyncio.CancelledError):
                    signal.cancel()
                    code = 'ABORTED'
                self.storage_error = code
                if selected and not self.halted:
                    try:
                        await self._disk(self.store.transact,
                            lambda state: jobs.fail_jobs(state, selected, code, self.now(), disposed=self.closed))
                        await self._refresh()
                    except Exception:
                        pass  # Running jobs remain durable until explicit recovery.
                if code == 'CLEANUP':
                    raise MemoryError('CLEANUP') from None
                if isinstance(error, asyncio.CancelledError):
                    raise
                return {'processed': 0, 'busy': False, 'code': code}
            finally:
                try:
                    await self._close_owner(registry)
                finally:
                    self._signals.discard(signal)
                    if lease in self._leases and not self.halted:
                        try:
                            await self._close_owner(lease)
                            self._leases.remove(lease)
                        except BaseException:
                            self._retain(lease)
                            raise MemoryError('CLEANUP') from None

    async def close(self):
        self.closed = True
        self.invalidate()
        pending = tuple(task for task in self._disk_tasks if not task.done())
        if pending:
            await asyncio.wait(pending, timeout=self.cleanup_timeout)
        settled_tasks = set()
        for task in tuple(self._disk_tasks):
            if task.done():
                self._adopt_storage_owners(task.exception() if not task.cancelled() else None)
                settled_tasks.add(task)
                self._disk_tasks.discard(task)
        for owner in tuple(self.retained_owners):
            if isinstance(owner, asyncio.Task) and owner.done() and not owner.cancelled():
                self._adopt_storage_owners(owner.exception())
                settled_tasks.add(owner)
        self._adopt_storage_owners()
        if any(not task.done() for task in pending) or self._process_lock.locked() or self._signals:
            return False
        # Actual failed provider owners remain reachable for explicit cleanup retry.
        owners, self.retained_owners = tuple(self.retained_owners), []
        survivors = []
        for owner in owners:
            if isinstance(owner, asyncio.Task):
                if not owner.done():
                    survivors.append(owner)
                elif not owner.cancelled() and owner not in settled_tasks:
                    self._adopt_storage_owners(owner.exception())
                continue
            if owner in self._leases:
                continue
            try:
                if hasattr(owner, 'aclose') or hasattr(owner, 'close'):
                    task = self._cleanup_tasks.get(id(owner))
                    if task is None or task.done():
                        task = (asyncio.create_task(owner.aclose()) if hasattr(owner, 'aclose')
                                else asyncio.create_task(asyncio.to_thread(owner.close)))
                        self._cleanup_tasks[id(owner)] = task
                    done, _ = await asyncio.wait((task,), timeout=self.cleanup_timeout)
                    if not done:
                        survivors.extend((owner, task))
                    else:
                        result = await task
                        self._cleanup_tasks.pop(id(owner), None)
                        if not hasattr(owner, 'aclose') and result is not True and getattr(owner, 'closed', None) is not True:
                            survivors.append(owner)
                else:
                    survivors.append(owner)
            except BaseException as error:
                self._adopt_storage_owners(error)
                survivors.append(owner)
        self._adopt_storage_owners()
        for owner in self.retained_owners:
            if not any(owner is previous for previous in survivors):
                survivors.append(owner)
        self.retained_owners = survivors
        if self.retained_owners:
            return False
        for lease in tuple(self._leases):
            try:
                await self._close_owner(lease)
                self._leases.remove(lease)
            except BaseException:
                self._retain(lease)
                return False
        return not self.retained_owners
