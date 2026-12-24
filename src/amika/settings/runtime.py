"""Owned native settings commands; Qt never performs storage or provider I/O."""

import asyncio
from collections.abc import Mapping
from copy import deepcopy
import inspect
from pathlib import Path
import re
from threading import RLock
import time

from amika.conversation.automation import Cancellation
from amika.core.files import StorageError
from amika.core.paths import AppPaths
from amika.core.worker import AsyncWorker
from amika.pap.image_provider import CleanupOwners
from amika.providers.errors import ProviderError
from .schema import SettingsError, bounded
from .transaction import SettingsWriteError


class SettingsRuntimeError(RuntimeError):
    def __init__(self, code='FAILED', *, owners=(), write_failure=None):
        messages = {'FAILED': 'Settings could not be completed. Retry.',
                    'TIMEOUT': 'Settings work is still stopping. Retry cleanup.',
                    'CLEANUP': 'Settings cleanup is incomplete. Wait and retry cleanup.',
                    'CLOSED': 'Settings are closed.', 'BUSY': 'Settings work is pending. Wait and retry.',
                    'LOCK_BUSY': 'Another settings operation is using the files. Wait a moment, then save again.',
                    'STORAGE': 'Settings storage is unavailable. Check access and retry.'}
        self.code = code if code in messages else 'FAILED'
        self.owners = tuple(owners)
        self.write_failure = write_failure
        super().__init__(messages[self.code])


class SettingsRuntime:
    """Admitted saves remain owned until their actual file operation finishes."""

    def __init__(self, paths, *, service_factory=None, progress_factory=None,
                 registry_factory=None, worker_factory=AsyncWorker,
                 io_timeout=10., cleanup_timeout=2., test_timeout=15.):
        if not isinstance(paths, AppPaths):
            raise SettingsError()
        root = Path(paths.root).absolute()
        if root == Path(root.anchor) or '..' in root.parts:
            raise SettingsError()
        for duration in (io_timeout, cleanup_timeout, test_timeout):
            if type(duration) not in (int, float) or not 0 < duration <= 120:
                raise SettingsError()
        self.paths = paths
        self.service = self.progress = None
        self._service_factory, self._progress_factory = service_factory, progress_factory
        self._registry_factory, self._worker_factory = registry_factory, worker_factory
        self.io_timeout, self.cleanup_timeout, self.test_timeout = io_timeout, cleanup_timeout, test_timeout
        self._worker = self._close_future = None
        self._commands = None
        self._lock = RLock()
        self._pending, self._io_tasks, self._tests, self._registries = set(), set(), {}, set()
        self._test_tasks = set()
        self._loaded = self._closing = self.halted = self._start_failed = False
        self.retained_owners = []
        self._escaped = CleanupOwners(exclude=(self,), on_add=self._retain)

    @property
    def ready(self):
        return self._loaded and not self._closing and not self.halted

    @property
    def busy(self):
        return bool(self._pending or self._io_tasks or self._tests or self._test_tasks or self.retained_owners)

    def _retain(self, owner):
        if owner is not None and all(owner is not item for item in self.retained_owners):
            self.retained_owners.append(owner)
        self.halted = True

    def _adopt_error(self, error):
        self._escaped.adopt_error(error)
        pending, seen = [error], set()
        while pending and len(seen) < 32:
            current = pending.pop()
            if current is None or id(current) in seen:
                continue
            seen.add(id(current))
            self._escaped.add(getattr(current, 'owner', None))
            pending.extend((getattr(current, '__cause__', None), getattr(current, '__context__', None)))

    def _observe_file(self, task):
        if not task.cancelled():
            self._adopt_error(task.exception())
        self._io_tasks.discard(task)

    async def _file(self, function, *args):
        task = asyncio.create_task(asyncio.to_thread(function, *args))
        self._io_tasks.add(task)
        task.add_done_callback(self._observe_file)
        try:
            done, _ = await asyncio.wait({task}, timeout=self.io_timeout)
            if not done:
                self._escaped.add(task)
                raise SettingsRuntimeError('TIMEOUT', owners=(task,))
            return task.result()
        except asyncio.CancelledError:
            # A cancelled asyncio waiter cannot stop the admitted disk write.
            self._escaped.add(task)
            raise
        except BaseException as error:
            self._adopt_error(error)
            raise

    def _storage(self):
        if self.service is None:
            from .service import SettingsService
            from amika.setup.progress import SetupProgress
            self.service = (self._service_factory or SettingsService)(self.paths)
            self.progress = (self._progress_factory or SetupProgress)(self.paths)

    def _snapshot(self):
        from .forms import resume_steps
        self._storage()
        document, progress = self.service.read(), self.progress.read()
        return {'document': document, 'progress': progress,
                'remaining': resume_steps(document, progress)}

    def _save(self, values):
        self._storage()
        step = values.get('step')
        complete = values.get('complete', True)
        if (set(values) - {'step', 'values', 'expected_version', 'complete'}
                or type(complete) is not bool or step == 'providers' and complete):
            raise SettingsError()
        deadline = time.monotonic() + min(.25, self.io_timeout / 2)
        while True:
            try:
                saved = self.service.save_form(step, values.get('values'), values.get('expected_version'))
                break
            except StorageError as error:
                # Lock contention is reported before the settings transaction starts.
                remaining = deadline - time.monotonic()
                if error.code != 'LOCK_BUSY' or remaining <= 0:
                    raise
                time.sleep(min(.02, remaining))
        if not complete:
            return {'document': saved}
        extras = {'language': saved['ui']['language']} if step == 'language' else {}
        self.progress.complete(step, **extras)
        return self._snapshot()

    def _preview(self, values):
        self._storage()
        return self.service.preview_form(values.get('step', 'providers'), values.get('values', {}),
                                         values.get('expected_version'))

    def _start_inputs(self, expected_version, expected_avatar):
        from amika.avatar.selection_store import read_avatar_settings
        from amika.setup.progress import REQUIRED_SETUP_STEPS
        from .forms import resume_steps

        self._storage()
        document, resolver = self.service.preview_form('start', {}, expected_version)
        avatar = read_avatar_settings(self.paths.root)
        if avatar['revision'] != expected_avatar:
            raise SettingsError('CONFLICT')
        if not REQUIRED_SETUP_STEPS.isdisjoint(resume_steps(document, avatar['progress'])):
            raise SettingsError('START_PREREQUISITES')
        return document, resolver

    async def _open_registry(self, document, resolver):
        from amika.providers.registry import ProviderRegistry

        factory = self._registry_factory or ProviderRegistry

        def construct():
            result = factory(document, resolver)
            if not inspect.isawaitable(result):
                self._registries.add(result)
            return result

        result = await self._file(construct)
        if inspect.isawaitable(result):
            result = await result
        self._registries.add(result)
        return result

    async def _start(self, operation, values):
        version, avatar = values.get('expected_version'), values.get('expected_avatar')
        if (set(values) != {'expected_version', 'expected_avatar'} or type(version) is not int
                or version < 0 or not isinstance(avatar, str) or not re.fullmatch('[0-9a-f]{64}', avatar)):
            raise SettingsError()
        if operation == 'complete_start':
            return await self._file(self.service.complete_start, version, avatar)
        document, resolver = await self._file(self._start_inputs, version, avatar)
        if self._registry_factory is None:
            from amika.providers.registry import configured_slot_available
            return await self._file(configured_slot_available, document, resolver, 'llm')
        registry = await self._open_registry(document, resolver)
        try:
            return registry.get('llm') is not None
        finally:
            if not await self._close_registry(registry):
                raise SettingsRuntimeError('CLEANUP', owners=self.retained_owners)

    async def _close_registry(self, registry):
        if registry not in self._registries:
            return True
        async def close():
            result = await registry.aclose()
            if result is False or getattr(registry, 'retained_owners', ()) or getattr(registry, 'halted', False):
                raise SettingsRuntimeError('CLEANUP', owners=(registry, *getattr(registry, 'retained_owners', ())))
            self._registries.discard(registry)
        task = asyncio.create_task(close())
        # The ledger must reuse this actual close instead of launching a second
        # registry close if its bounded waiter expires.
        self._escaped.tasks[id(registry)] = task
        try:
            done, _ = await asyncio.wait({task}, timeout=self.cleanup_timeout)
            if not done:
                self._escaped.add(registry)
                return False
            await task
            self._escaped._remove(registry)
            return True
        except BaseException as error:
            self._adopt_error(error)
            self._escaped.add(registry)
            return False

    def _track_test_task(self, task):
        self._test_tasks.add(task)
        def finished(item):
            if not item.cancelled():
                self._adopt_error(item.exception())
            self._test_tasks.discard(item)
        task.add_done_callback(finished)
        return task

    async def _test(self, values):
        from amika.providers.registry import SLOT_CAPABILITIES
        slot = values.get('slot')
        if slot not in SLOT_CAPABILITIES:
            raise SettingsError()
        cancellation = Cancellation()
        deadline = time.monotonic() + self.test_timeout
        def fence():
            if cancellation.is_set() or self._closing:
                raise ProviderError('ABORTED')
            if time.monotonic() >= deadline:
                raise ProviderError('TIMEOUT')
        owner = asyncio.current_task()
        self._tests[owner] = cancellation
        registry = None
        children = []
        try:
            document, resolver = await self._file(self._preview, values)
            fence()
            acquisition = self._track_test_task(asyncio.create_task(self._open_registry(document, resolver)))
            children.append(acquisition)
            done, _ = await asyncio.wait({acquisition}, timeout=max(0, deadline - time.monotonic()))
            if not done:
                self._escaped.add(acquisition)
                raise SettingsRuntimeError('CLEANUP', owners=(acquisition,))
            registry = acquisition.result()
            fence()
            provider = registry.get(slot)
            fence()
            if provider is None:
                raise ProviderError(registry.status(slot).get('code', 'UNCONFIGURED'))
            milliseconds = max(1, int((deadline - time.monotonic()) * 1000))
            request = {'messages': [{'role': 'user', 'content': 'hello'}], 'maxTokens': 8,
                       '_nativeCleanup': True, 'cancel_event': cancellation,
                       'timeouts': {'firstByteMs': min(5000, milliseconds),
                                    'idleMs': min(5000, milliseconds), 'totalMs': milliseconds}}
            if slot == 'memoryEmbedding':
                operation = provider.health(request)
            elif SLOT_CAPABILITIES[slot] in ('llm', 'images'):
                operation = provider.complete(request)
            else:
                raise ProviderError('UNSUPPORTED')
            async def invoke():
                try:
                    fence()
                except BaseException:
                    if inspect.iscoroutine(operation):
                        operation.close()
                    raise
                return await operation
            task = self._track_test_task(asyncio.create_task(invoke()))
            children.append(task)
            done, _ = await asyncio.wait({task}, timeout=max(0, deadline - time.monotonic()))
            if not done:
                cancellation.cancel()
                task.cancel()
                self._escaped.add(task)
                raise SettingsRuntimeError('CLEANUP', owners=(task,))
            await task
            fence()
            return {'available': True, 'code': None, 'slot': slot}
        except ProviderError as error:
            self._adopt_error(error)
            if error.code == 'CLEANUP':
                self.halted = True
            return {'available': False, 'code': error.code, 'slot': slot}
        except asyncio.CancelledError:
            cancellation.cancel()
            raise
        finally:
            cancellation.cancel()
            for child in children:
                if not child.done():
                    # Factory acquisition is retained without repeated cancellation:
                    # its late registry is adopted inside the actual task.
                    if child is not children[0] and not child.cancelling():
                        child.cancel()
                    done, _ = await asyncio.wait({child}, timeout=self.cleanup_timeout)
                    if not done:
                        self._escaped.add(child)
                if child.done() and not child.cancelled():
                    self._adopt_error(child.exception())
            if (registry is None and children and children[0].done()
                    and not children[0].cancelled() and children[0].exception() is None):
                registry = children[0].result()
            if (registry is not None and not any(not child.done() for child in children)
                    and not await self._close_registry(registry)):
                self.halted = True
            self._tests.pop(owner, None)

    def cancel_test(self):
        with self._lock:
            for cancellation in tuple(self._tests.values()):
                cancellation.cancel()

    async def _cleanup(self):
        self.cancel_test()
        if self._io_tasks:
            await asyncio.wait(set(self._io_tasks), timeout=self.cleanup_timeout)
        if self._test_tasks:
            await asyncio.wait(set(self._test_tasks), timeout=self.cleanup_timeout)
        if self._tests or self._io_tasks or self._test_tasks:
            return False
        for registry in tuple(self._registries):
            self._escaped.add(registry)
        clean = await self._escaped.close(self.cleanup_timeout)
        confirmed = tuple(self._escaped.confirmed)
        self.retained_owners = [item for item in self.retained_owners
                                if all(item is not proof for proof in confirmed)]
        self._registries = {item for item in self._registries
                            if all(item is not proof for proof in confirmed)}
        self._escaped.confirmed.clear()
        external = [item for item in self.retained_owners if item is not self._worker]
        if clean and not external and not self._registries:
            if not self.retained_owners:
                self.halted = False
            return True
        return False

    async def _handle(self, request):
        operation, values = request
        if self._commands is None:
            self._commands = asyncio.Lock()
        try:
            # Tests may cancel while a save owns storage; file commands are serialized.
            async with self._commands:
                if operation in ('close', 'retry_cleanup'):
                    if not await self._cleanup():
                        raise SettingsRuntimeError('CLEANUP', owners=self.retained_owners)
                    if operation == 'close':
                        return True
                    result = await self._file(self._snapshot)
                    self._loaded = True
                    return result
                if self._closing:
                    raise SettingsRuntimeError('CLOSED')
                if self.halted:
                    raise SettingsRuntimeError('CLEANUP', owners=self.retained_owners)
                if operation == 'load':
                    result = await self._file(self._snapshot)
                    self._loaded = True
                    return result
                if not self._loaded:
                    raise SettingsRuntimeError('BUSY')
                if operation == 'save':
                    return await self._file(self._save, values)
                if operation == 'discover_cameras':
                    from amika.vision.camera_inventory import discover_camera_choices
                    if values:
                        raise SettingsError()
                    return await self._file(discover_camera_choices)
                if operation in ('prepare_start', 'complete_start'):
                    return await self._start(operation, values)
                if operation == 'test':
                    result = await self._test(values)
                    if self.halted:
                        raise SettingsRuntimeError('CLEANUP', owners=self.retained_owners)
                    return result
                raise SettingsError()
        except (SettingsError, SettingsRuntimeError):
            raise
        except asyncio.CancelledError:
            raise
        except BaseException as error:
            self._adopt_error(error)
            if self.halted:
                raise SettingsRuntimeError('CLEANUP') from None
            if isinstance(error, StorageError) and error.code == 'LOCK_BUSY':
                raise SettingsRuntimeError('LOCK_BUSY') from None
            write_failure = None
            if isinstance(error, SettingsWriteError):
                write_failure = error.diagnostic
            elif operation == 'save':
                if isinstance(error, OSError):
                    error = StorageError(os_error=error)
                if isinstance(error, StorageError) and error.os_code is not None:
                    write_failure = 'storage', error.operation, error.os_code
            raise SettingsRuntimeError('STORAGE', write_failure=write_failure) from None

    def submit(self, operation, payload=None):
        if (operation not in ('load', 'save', 'test', 'retry_cleanup', 'prepare_start',
                              'complete_start', 'discover_cameras')
                or payload is not None and not isinstance(payload, Mapping)):
            raise SettingsError()
        values = deepcopy(dict(payload or {}))
        bounded(values)
        with self._lock:
            if self._closing or self.halted and operation != 'retry_cleanup':
                raise SettingsRuntimeError('CLOSED' if self._closing else 'CLEANUP')
            if self._worker is None:
                if operation != 'load':
                    raise SettingsRuntimeError('BUSY')
                self._worker = self._worker_factory(self._handle, capacity=4)
                try:
                    self._worker.start()
                except BaseException:
                    self._start_failed = True
                    self._retain(self._worker)
                    raise SettingsRuntimeError('CLEANUP') from None
            future = self._worker.submit((operation, values))
            self._pending.add(future)
            future.add_done_callback(lambda item: self._pending.discard(item))
            return future

    def close(self, timeout=0):
        with self._lock:
            self._closing = True
            self.cancel_test()
            if self._worker is None:
                return True
            if self._start_failed:
                self._worker.close(timeout=timeout)
                return False
            if self._close_future is None:
                try:
                    self._close_future = self._worker.submit(('close', {}))
                except RuntimeError:
                    return False
            if not self._close_future.done():
                return False
            try:
                clean = self._close_future.result() is True
            except BaseException:
                self._close_future = None
                return False
            if not clean:
                self._close_future = None
                return False
            stopped = self._worker.close(timeout=timeout)
            if stopped:
                self.retained_owners = [item for item in self.retained_owners if item is not self._worker]
                if not self.retained_owners and not self._escaped.retained_owners:
                    self.halted = False
            return stopped and not self.halted and not self.retained_owners

    def shutdown(self, timeout=3):
        deadline = time.monotonic() + max(0, timeout)
        while not self.close(timeout=0):
            if time.monotonic() >= deadline:
                self._retain(self._worker)
                return False
            time.sleep(.01)
        return True
