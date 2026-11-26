"""One owned memory loop, bridged to native chat without Qt or disk on its thread."""

import asyncio
from threading import Event, RLock
import time

from amika.conversation.automation import Cancellation
from amika.core.worker import AsyncWorker
from .errors import MemoryError


class MemoryRuntime:
    def __init__(self, paths, registry_factory, *, manager_factory=None, worker_factory=AsyncWorker,
                 managed_bge_factory=None):
        """The optional factory takes a cancellation Event and returns an owned BGE service."""
        if manager_factory is None:
            from .store import MemoryStore
            from .memory_manager import MemoryManager
            def manager_factory():
                return MemoryManager(MemoryStore(paths), registry_factory,
                    managed_embedding=self._managed_embedding if managed_bge_factory is not None else None)
        self.manager = manager_factory()
        self._worker_factory = worker_factory
        self._worker = self._close_future = None
        self._worker_start_failed = False
        self._ready = self._closing = self.halted = False
        self._lock = RLock()
        self._close_started = None
        self.retained_owners = []
        self._process_future = None
        self._next_process = 0.
        self._bge_factory = managed_bge_factory
        self._bge_stop = Event()
        self._bge_start = self._bge_service = None
        self._bge_provider = None
        self._bge_owners = []
        self._manager_closed = False

    @property
    def ready(self):
        return (self._ready and not self._closing and not self.halted
                and not getattr(self.manager, 'halted', False))

    def capture_context(self):
        return self.manager.capture_context() if self.ready else None

    def current(self, token):
        return self.ready and token is not None and self.manager.generation_current(token)

    def invalidate(self):
        self.manager.invalidate()

    def _retain(self, owner):
        if owner is not None and not any(owner is old for old in self.retained_owners):
            self.retained_owners.append(owner)
        if not self.halted:
            self.halted = True
            self.invalidate()

    async def _start_managed_bge(self):
        if self._bge_stop.is_set():
            return
        try:
            service = await asyncio.to_thread(self._bge_factory, self._bge_stop)
        except BaseException as error:
            self._bge_owners.extend(getattr(error, 'retained_owners', ()))
        else:
            if service is not None:
                self._bge_service = service
                self._bge_owners.append(service)
                if not self._bge_stop.is_set():
                    from .managed_embedding import ManagedLocalEmbedding
                    from amika.providers.errors import ProviderError
                    try:
                        self._bge_provider = ManagedLocalEmbedding(service)
                    except ProviderError:
                        pass

    def _managed_embedding(self):
        if not self._bge_stop.is_set() and self._bge_service is not None and self._bge_service.running:
            return self._bge_provider

    def _open_result(self, result):
        self._ready = True
        if self._bge_factory is not None and self._bge_start is None and not self._closing:
            self._bge_start = asyncio.create_task(self._start_managed_bge())
        return self._ui_status(result)

    @staticmethod
    def _stop_bge_owner(owner):
        try:
            close = getattr(owner, 'retry_cleanup', None) or getattr(owner, 'close', None) or owner.stop
            return close() is True and not getattr(owner, 'cleanup_pending', False)
        except BaseException:
            return False

    async def _close_managed_bge(self):
        if self._bge_start is not None and not self._bge_start.done():
            return False
        if self._bge_provider is not None:
            try:
                await self._bge_provider.aclose()
            except Exception:
                return False
            self._bge_provider = None
        while self._bge_owners:
            if not await asyncio.to_thread(self._stop_bge_owner, self._bge_owners[0]):
                return False
            self._bge_owners.pop(0)
        self._bge_service = None
        return True

    async def _handle(self, request):
        operation, values = request
        try:
            if operation == 'open':
                return self._open_result(await self.manager.open())
            if operation == 'recover_locks':
                return self._open_result(await self.manager.recover_locks())
            if operation == 'close':
                if not self._manager_closed:
                    self._manager_closed = await self.manager.close() is True
                return self._manager_closed and await self._close_managed_bge()
            if operation == 'import':
                if 'path' in values:
                    values['selected_path'] = values.pop('path')
                return await self.manager.import_legacy(**values)
            if operation == 'status':
                return self._ui_status(await self.manager.status(**values))
            if operation == 'archive_playback':
                from .speech_memory import archive_playback_record
                return await archive_playback_record(self.manager, **values)
            if operation == 'query':
                from .conversation_memory import recall_conversation
                return await recall_conversation(self.manager, values['query'],
                    values.get('history', ()), cancel_event=values.get('cancel_event'))
            return await getattr(self.manager, operation)(**values)
        except MemoryError as error:
            if error.code == 'CLEANUP':
                for owner in getattr(self.manager, 'retained_owners', ()):
                    self._retain(owner)
                self._retain(self.manager)
            raise
        finally:
            for owner in getattr(self.manager, 'retained_owners', ()):
                self._retain(owner)
            if getattr(self.manager, 'halted', False):
                self._retain(self.manager)

    def _ui_status(self, result):
        if isinstance(result, dict) and 'recordsJobs' in result:
            result = {**result, 'jobCounts': result.get('jobs'), 'jobs': result['recordsJobs']}
        if isinstance(result, dict) and self._bge_factory is not None:
            state = 'unavailable'
            if self._bge_start is not None and not self._bge_start.done():
                state = 'starting'
            elif self._bge_provider is not None and self._managed_embedding() is not None:
                state = 'ready'
            elif self._bge_owners:
                state = 'cleanup_pending'
            result = {**result, 'managedEmbedding': state}
        return result

    def submit(self, operation, payload=None):
        if operation not in ('open', 'recover_locks', 'status', 'process', 'preview_delete', 'forget', 'retry',
                             'rebuild', 'import', 'query', 'archive_playback'):
            raise MemoryError('INVALID_MEMORY', 400)
        with self._lock:
            if self._closing or self.halted:
                raise MemoryError('CLEANUP' if self.halted else 'MEMORY_DISABLED')
            if self._worker is None:
                if operation != 'open':
                    raise MemoryError('MEMORY_DISABLED')
                self._worker = self._worker_factory(self._handle, capacity=16)
                try:
                    self._worker.start()
                except BaseException:
                    self._worker_start_failed = True
                    self._retain(self._worker)
                    raise MemoryError('CLEANUP') from None
            return self._worker.submit((operation, dict(payload or {})))

    async def _bridge(self, operation, payload, caller_cancel=None, *, timeout=3.0):
        cancellation = Cancellation()
        payload = {**payload, 'cancel_event': cancellation}
        future = self.submit(operation, payload)
        wrapped = asyncio.wrap_future(future)
        deadline = time.monotonic() + timeout
        stopped_at = None
        try:
            while not wrapped.done():
                if (caller_cancel is not None and caller_cancel.is_set()) or time.monotonic() >= deadline:
                    cancellation.cancel()
                    stopped_at = stopped_at or time.monotonic()
                if stopped_at is not None and time.monotonic() - stopped_at >= 3:
                    self._retain(self._worker)
                    raise MemoryError('CLEANUP')
                await asyncio.sleep(.01)
            result = wrapped.result()
            if cancellation.is_set():
                raise MemoryError('MEMORY_CANCELLED')
            return result
        except asyncio.CancelledError:
            cancellation.cancel()
            done, _ = await asyncio.wait([wrapped], timeout=3)
            if not done:
                self._retain(self._worker)
                raise MemoryError('CLEANUP') from None
            if not wrapped.cancelled():
                wrapped.exception()
            if self._closing and not (caller_cancel is not None and caller_cancel.is_set()):
                raise MemoryError('MEMORY_DISABLED') from None
            raise

    async def query(self, query, history, caller_cancel=None):
        if not self.ready:
            return None
        token = self.capture_context()
        result = await self._bridge('query', {'query': query, 'history': history}, caller_cancel)
        return (token, result) if self.current(token) and self.manager.bundle_current(result) else None

    async def archive_playback(self, record, caller_cancel=None):
        if not self.ready:
            return False
        return await self._bridge('archive_playback', {'record': record}, caller_cancel)

    def tick(self):
        """Poll due jobs after explicit enable; no storage work on the GUI thread."""
        if self._process_future is not None and self._process_future.done():
            try:
                self._process_future.result()
            except BaseException:
                pass  # Manager retains fixed-code status and failed cleanup owners.
            self._process_future = None
        if (self.ready and self.capture_context() is not None and self._process_future is None
                and time.monotonic() >= self._next_process):
            self._next_process = time.monotonic() + 1.
            self._process_future = self.submit('process')

    def close(self, timeout=0):
        with self._lock:
            if not self._closing:
                self._closing = True
                self._bge_stop.set()
                self.invalidate()
                self._close_started = time.monotonic()
                if self._worker is not None and not self._worker_start_failed:
                    self._close_future = self._worker.submit(('close', {}))
            if self._worker is None:
                return True
            if self._worker_start_failed:
                self._close_worker(timeout)
                return False
            # The retiring runtime owns its pending BGE work, including bounded
            # native cleanup retries that can legitimately exceed the GUI grace period.
            manager_unsettled = self._bge_start is None or not self._manager_closed
            if self._close_future is not None and not self._close_future.done():
                if manager_unsettled and time.monotonic() - self._close_started >= 3:
                    self._retain(self._worker)
                return False
            if self._close_future is not None:
                try:
                    if self._close_future.result() is not True:
                        if manager_unsettled and time.monotonic() - self._close_started >= 3:
                            self._retain(self.manager)
                        self._close_future = self._worker.submit(('close', {}))
                        return False
                except BaseException:
                    self._retain(self.manager)
                    if self._bge_start is not None:
                        self._close_future = self._worker.submit(('close', {}))
                        return False
            stopped = self._close_worker(timeout)
            if not stopped and time.monotonic() - self._close_started >= 3:
                self._retain(self._worker)
            return stopped and not self.halted and not self.retained_owners

    def _close_worker(self, timeout):
        try:
            stopped = self._worker.close(timeout=timeout)
        except BaseException:
            self._retain(self._worker)
            return False
        thread = getattr(self._worker, '_thread', None)
        return stopped and (thread is None or not thread.is_alive())

    def shutdown(self, timeout=3.0):
        deadline = time.monotonic() + max(0, timeout)
        while not self.close(timeout=0):
            if time.monotonic() >= deadline:
                if self._bge_start is None or not self._manager_closed:
                    self._retain(self._worker)
                return False
            time.sleep(.01)
        return True
