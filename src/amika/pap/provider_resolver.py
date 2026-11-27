"""Explicit selection and local-only readiness fallback before generation starts."""

import asyncio
from dataclasses import replace
import inspect
import time

from .contracts import GenerationParams, ImageResult, PapError
from .image_provider import CleanupOwners, ImageProvider, UnconfiguredProvider, cancelled, seconds, setting

LOCAL_PROVIDERS = ('comfyui', 'comfyui-managed', 'sdcpp')
PROVIDERS = (*LOCAL_PROVIDERS, 'cloud')


class ProviderResolver(ImageProvider):
    def __init__(self, config, *, factories=None, clock=time.monotonic):
        self.config, self.factories, self.clock = config, dict(factories or {}), clock
        self.current_provider = None
        self.current_provider_name = None
        self.selection_revision = 0
        self._providers, self._tasks = set(), set()
        self._failed_providers, self._error_owners = set(), {}
        self._cleanup_tasks = {}
        self._closed_providers = set()
        self._submission_callback = None
        self._submission_callback_set = False
        self._prepare_lock = asyncio.Lock()
        self._cancel_event = asyncio.Event()
        self._halted = False
        self._ready_at = None
        self._active = False
        self._generation_task = None
        self._escaped = CleanupOwners(exclude=(self,))
        self._cache_s = setting(config, 'readiness_cache_s',
                                setting(config, 'availability_cache_ms', 30000) / 1000)
        if type(self._cache_s) not in (int, float) or not 0 <= self._cache_s <= 3600:
            raise PapError('BAD_REQUEST')
        self._cleanup_s = seconds(config, 'cleanup_timeout_s', 2)
        self._health_s = seconds(config, 'health_timeout_s', 10)
        self._managed_prepare_s = seconds(config, 'managed_prepare_timeout_s', 300)

    @property
    def name(self):
        return self.current_provider_name or setting(self.config, 'provider', 'auto')

    @property
    def retained_owners(self):
        owners = list(self._tasks)
        owners.extend(self._escaped.retained_owners)
        if self._halted and self._generation_task is not None:
            owners.append(self._generation_task)
        owners.extend(self._failed_providers)
        for values in self._error_owners.values():
            owners.extend(owner for owner in values if all(owner is not held for held in owners))
        for provider in self._providers:
            owners.extend(getattr(provider, 'retained_owners', ()))
            if getattr(provider, 'halted', False) and provider not in owners:
                owners.append(provider)
        return tuple(owners)

    @property
    def halted(self):
        return self._halted or bool(self._escaped.retained_owners) or any(getattr(provider, 'halted', False)
                                  for provider in self._providers)

    def _order(self):
        selected = setting(self.config, 'provider', 'auto')
        if selected != 'auto':
            if selected not in PROVIDERS:
                raise PapError('BAD_REQUEST')
            return (selected,)
        order = setting(self.config, 'auto_order', LOCAL_PROVIDERS)
        if type(order) not in (list, tuple):
            raise PapError('BAD_REQUEST')
        # Cloud is paid and can only be selected explicitly.
        return tuple(dict.fromkeys(name for name in order if name in LOCAL_PROVIDERS))

    async def _wait(self, awaitable, timeout, event=None, *, observe_cancel=True):
        task = asyncio.ensure_future(awaitable)
        self._tasks.add(task)
        task.add_done_callback(self._observe_task)
        deadline, wall_deadline = self.clock() + timeout, time.monotonic() + timeout
        try:
            while not task.done():
                if observe_cancel and (cancelled(event) or self._cancel_event.is_set()):
                    raise PapError('CANCELLED')
                if self.clock() >= deadline or time.monotonic() >= wall_deadline:
                    raise PapError('TIMEOUT')
                await asyncio.wait({task}, timeout=0.025)
            if observe_cancel and (cancelled(event) or self._cancel_event.is_set()):
                raise PapError('CANCELLED')
            if self.clock() >= deadline or time.monotonic() >= wall_deadline:
                raise PapError('TIMEOUT')
            return task.result()
        finally:
            if task.done():
                self._tasks.discard(task)
                if not task.cancelled():
                    self._observe_task(task)

    def _observe_task(self, task):
        if not task.cancelled():
            managed = tuple(owner for provider in self._providers
                            for owner in getattr(provider, 'retained_owners', ()))
            self._escaped.adopt_error(task.exception(), exclude=(task, *self._providers, *managed))

    async def _factory(self, name):
        factory = self.factories.get(name)
        if factory is not None:
            # Sync factories are short constructor calls; no I/O/install is permitted there.
            provider = factory(self.config)
            if inspect.isawaitable(provider):
                provider = await provider
        elif name == 'comfyui':
            from .providers.comfyui import ComfyUiProvider
            provider = ComfyUiProvider(self.config)
        elif name == 'cloud':
            from .providers.cloud import CloudProvider
            provider = CloudProvider(self.config)
        else:
            provider = UnconfiguredProvider(name)
        self._providers.add(provider)
        self._closed_providers.discard(provider)
        if not all(callable(getattr(provider, method, None))
                   for method in ('prepare', 'generate', 'cancel', 'release')):
            raise PapError('UNAVAILABLE')
        # Adoption happens inside the actual construction task, even after its waiter expires.
        return provider

    async def _drain_tasks(self):
        deadline = time.monotonic() + self._cleanup_s
        while self._tasks and time.monotonic() < deadline:
            done = {task for task in self._tasks if task.done()}
            for task in done:
                if not task.cancelled():
                    self._observe_task(task)
            self._tasks.difference_update(done)
            if self._tasks:
                await asyncio.wait(self._tasks, timeout=0.025)
        if self._tasks:
            self._halted = True
            raise PapError('CLEANUP', owners=self.retained_owners)
        if self._escaped.retained_owners:
            self._halted = True
            raise PapError('CLEANUP', owners=self.retained_owners)

    async def _release_provider(self, provider):
        try:
            await self._provider_cleanup(provider, 'release')
            if getattr(provider, 'retained_owners', ()) or getattr(provider, 'halted', False):
                raise PapError('CLEANUP')
            self._providers.discard(provider)
            self._failed_providers.discard(provider)
            self._error_owners.pop(provider, None)
            self._closed_providers.discard(provider)
            for key in tuple(self._cleanup_tasks):
                if key[0] is provider and self._cleanup_tasks[key].done():
                    self._cleanup_tasks.pop(key)
        except BaseException as error:
            self._retain_failure(provider, error)
            raise PapError('CLEANUP', owners=(provider, *self.retained_owners)) from None

    def _retain_failure(self, provider, error):
        self._failed_providers.add(provider)
        owners = list(self._error_owners.get(provider, ()))
        for owner in getattr(error, 'owners', ()):
            if all(owner is not current for current in owners):
                owners.append(owner)
        self._error_owners[provider] = tuple(owners)
        self._halted = True

    async def _provider_cleanup(self, provider, method):
        if provider in self._closed_providers:
            return
        key = (provider, method)
        other_method = 'release' if method == 'cancel' else 'cancel'
        previous = self._cleanup_tasks.get((provider, other_method))
        if previous is not None and not previous.done():
            await self._wait(previous, self._cleanup_s, observe_cancel=False)
            self._cleanup_tasks.pop((provider, other_method), None)
            if other_method == 'release':
                self._closed_providers.add(provider)
                return
        if (other_method == 'release' and previous is not None and previous.done()
                and not previous.cancelled() and previous.exception() is None):
            self._closed_providers.add(provider)
            self._cleanup_tasks.pop((provider, other_method), None)
            return
        task = self._cleanup_tasks.get(key)
        if task is not None and task.done() and not task.cancelled() and task.exception() is None:
            self._cleanup_tasks.pop(key, None)
            if method == 'release':
                self._closed_providers.add(provider)
            return
        if task is None or task.done():
            if task is not None and not task.cancelled():
                task.exception()
            task = asyncio.create_task(getattr(provider, method)())
            self._cleanup_tasks[key] = task
        await self._wait(task, self._cleanup_s, observe_cancel=False)
        self._cleanup_tasks.pop(key, None)
        if method == 'release':
            self._closed_providers.add(provider)

    def set_submission_callback(self, callback):
        if callback is not None and not callable(callback):
            raise PapError('BAD_REQUEST')
        self._submission_callback = callback
        self._submission_callback_set = True
        if self.current_provider is not None:
            setter = getattr(self.current_provider, 'set_submission_callback', None)
            if setter is not None:
                setter(callback)

    def set_recovery_callback(self, callback):
        setter = getattr(self.current_provider, 'set_recovery_callback', None)
        if setter is not None:
            setter(callback)

    async def recover_submission(self, identity, *, discard=False):
        """Recover through the original provider type without readiness or fallback."""
        name = 'comfyui-managed' if 'managedRun' in identity else 'comfyui'
        if name not in self._order():
            raise PapError('UNAVAILABLE')
        provider = await self._factory(name)
        recover = getattr(provider, 'recover_submission', None)
        if recover is None:
            raise PapError('UNAVAILABLE')
        return await recover(identity, discard=discard)

    async def prepare(self, cancel_event=None):
        revision = self.selection_revision
        if cancelled(cancel_event):
            raise PapError('CANCELLED')
        async with self._prepare_lock:
            if self._active and self.current_provider is not None:
                raise PapError('BUSY')
            if revision != self.selection_revision:
                raise PapError('CANCELLED')
            if self.halted or self._tasks:
                raise PapError('CLEANUP', owners=self.retained_owners)
            self._cancel_event.clear()
            if (self.current_provider is not None and self._ready_at is not None
                    and 0 <= self.clock() - self._ready_at < self._cache_s):
                return self.current_provider
            if self.current_provider is not None:
                await self._release_provider(self.current_provider)
                self.current_provider = self.current_provider_name = None
            last_error = PapError('UNAVAILABLE')
            for name in self._order():
                provider = None
                try:
                    preparation_s = (self._managed_prepare_s if name in ('sdcpp', 'comfyui-managed')
                                     else self._health_s)
                    provider = await self._wait(self._factory(name), preparation_s, cancel_event)
                    result = await self._wait(provider.prepare(cancel_event), preparation_s,
                                              cancel_event)
                    if result is False or result is None:
                        raise PapError('UNAVAILABLE')
                    if revision != self.selection_revision or cancelled(cancel_event):
                        raise PapError('CANCELLED')
                    if getattr(provider, 'retained_owners', ()) or getattr(provider, 'halted', False):
                        raise PapError('CLEANUP')
                    self.current_provider, self.current_provider_name = provider, name
                    setter = getattr(provider, 'set_submission_callback', None)
                    if setter is not None and self._submission_callback_set:
                        setter(self._submission_callback)
                    self._ready_at = self.clock()
                    return provider
                except asyncio.CancelledError:
                    last_error = PapError('CANCELLED')
                except PapError as error:
                    last_error = error
                except Exception:
                    last_error = PapError('UNAVAILABLE')
                # Cancel actual preparation first, then adopt late factory/prepare owners.
                if provider is not None:
                    try:
                        await self._provider_cleanup(provider, 'cancel')
                    except BaseException as error:
                        self._retain_failure(provider, error)
                        raise PapError('CLEANUP', owners=self.retained_owners) from None
                await self._drain_tasks()
                for owned in tuple(self._providers):
                    await self._release_provider(owned)
                if last_error.code in ('CANCELLED', 'CLEANUP') or self._cancel_event.is_set():
                    raise last_error
            raise last_error

    async def generate(self, params, on_progress=None, cancel_event=None):
        if not isinstance(params, GenerationParams):
            raise PapError('BAD_REQUEST')
        if self._active:
            raise PapError('BUSY')
        self._active = True
        self._generation_task = asyncio.current_task()
        try:
            provider = self.current_provider or await self.prepare(cancel_event)
            if cancelled(cancel_event) or self._cancel_event.is_set():
                raise PapError('CANCELLED')
            if self.halted:
                raise PapError('CLEANUP', owners=self.retained_owners)
            revision = self.selection_revision
            override = params.provider_overrides.get(self.current_provider_name)
            if override is None and self.current_provider_name == 'comfyui-managed':
                override = params.provider_overrides.get('comfyui')
            if override:
                params = replace(params, provider_overrides={name: dict(values)
                                 for name, values in params.provider_overrides.items()},
                                 **dict(override))
            # Invocation is the generation boundary: errors here never select another provider.
            def observed(value):
                if (on_progress is not None and revision == self.selection_revision
                        and not cancelled(cancel_event) and not self._cancel_event.is_set()):
                    try:
                        on_progress(value)
                    except Exception:
                        pass
            try:
                result = await provider.generate(params, observed, cancel_event)
            except PapError:
                raise
            except asyncio.CancelledError:
                raise PapError('CANCELLED', owners=self.retained_owners) from None
            except Exception as error:
                if getattr(error, 'owners', ()) or getattr(provider, 'retained_owners', ()):
                    self._retain_failure(provider, error)
                    raise PapError('CLEANUP', owners=self.retained_owners) from None
                raise PapError('FAILED') from None
            if (revision != self.selection_revision or cancelled(cancel_event)
                    or self._cancel_event.is_set()):
                raise PapError('CANCELLED')
            if not isinstance(result, ImageResult):
                raise PapError('FAILED')
            return result
        finally:
            self._active = False
            self._generation_task = None

    async def cancel(self):
        self.selection_revision += 1
        self._ready_at = None
        self._cancel_event.set()
        for provider in tuple(self._providers):
            try:
                await self._provider_cleanup(provider, 'cancel')
            except BaseException as error:
                self._retain_failure(provider, error)
                raise PapError('CLEANUP', owners=(provider, *self.retained_owners)) from None
        await self._drain_tasks()
        generation = self._generation_task
        if generation is not None and generation is not asyncio.current_task():
            done, _ = await asyncio.wait({generation}, timeout=self._cleanup_s)
            if not done:
                self._halted = True
                raise PapError('CLEANUP', owners=self.retained_owners)

    async def release(self):
        try:
            await self.cancel()
        except PapError as error:
            if (error.code != 'CLEANUP' or not self._escaped.retained_owners
                    or self._tasks or self._generation_task is not None):
                raise
            if not await self._escaped.close(self._cleanup_s):
                raise PapError('CLEANUP', owners=self.retained_owners) from None
            await self.cancel()
        # A late factory can only become visible after its actual task has finished.
        for provider in tuple(self._providers):
            await self._release_provider(provider)
        self.current_provider = self.current_provider_name = None
        self._halted = False
        self._escaped.confirmed.clear()

    async def reconfigure(self, config):
        cache_s = setting(config, 'readiness_cache_s',
                          setting(config, 'availability_cache_ms', 30000) / 1000)
        if type(cache_s) not in (int, float) or not 0 <= cache_s <= 3600:
            raise PapError('BAD_REQUEST')
        cleanup_s = seconds(config, 'cleanup_timeout_s', 2)
        health_s = seconds(config, 'health_timeout_s', 10)
        managed_prepare_s = seconds(config, 'managed_prepare_timeout_s', 300)
        await self.release()
        self.config = config
        self._cache_s, self._cleanup_s, self._health_s = cache_s, cleanup_s, health_s
        self._managed_prepare_s = managed_prepare_s
