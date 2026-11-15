"""Async provider interface and bounded ownership of HTTP work and cleanup."""

import asyncio
import inspect
import json
import math
import time
import weakref

import httpx

from .contracts import PapError


class RejectedResponse(PapError):
    """A received failure status is distinct from a missing submission acknowledgement."""


class CleanupOwners:
    """Keep escaped task/handle owners until their actual cleanup confirms closure."""

    def __init__(self, *, exclude=(), on_add=None):
        self.owners, self.tasks, self.confirmed = [], {}, []
        self.exclude, self.on_add = tuple(exclude), on_add
        self._closed = {}

    @property
    def retained_owners(self):
        return (*self.owners, *self.tasks.values())

    def add(self, owner, *, exclude=()):
        proof = self._closed.get(id(owner))
        previously_closed = (proof() is owner if isinstance(proof, weakref.ReferenceType)
                             else proof is owner)
        if (owner is None or any(owner is item for item in (*self.exclude, *exclude))
                or previously_closed or any(owner is item for item in self.confirmed)
                or any(owner is item for item in self.owners)):
            return
        self.owners.append(owner)
        if self.on_add:
            self.on_add(owner)

    def adopt_error(self, error, *, exclude=()):
        pending, seen = [error], set()
        while pending and len(seen) < 32:
            current = pending.pop()
            if current is None or id(current) in seen:
                continue
            seen.add(id(current))
            for attribute in ('owners', 'retained_owners'):
                for owner in getattr(current, attribute, ()):
                    self.add(owner, exclude=exclude)
            pending.extend((getattr(current, '__cause__', None),
                            getattr(current, '__context__', None)))

    def observe(self, task):
        if not task.cancelled():
            self.adopt_error(task.exception(), exclude=(task,))

    def _remove(self, owner):
        self.owners = [item for item in self.owners if item is not owner]
        self.tasks.pop(id(owner), None)
        self.confirmed.append(owner)
        key = id(owner)
        try:
            def forgotten(reference):
                if self._closed.get(key) is reference:
                    self._closed.pop(key, None)
            self._closed[key] = weakref.ref(owner, forgotten)
        except TypeError:
            self._closed[key] = owner

    async def close(self, timeout):
        deadline, attempted = time.monotonic() + timeout, set()
        while True:
            remaining = [owner for owner in self.owners if id(owner) not in attempted]
            if not remaining:
                break
            for owner in remaining:
                attempted.add(id(owner))
                if isinstance(owner, asyncio.Future):
                    if not owner.done():
                        await asyncio.wait({owner}, timeout=max(0, deadline - time.monotonic()))
                    if owner.done():
                        self.observe(owner)
                        self._remove(owner)
                    continue
                cleanup = (getattr(owner, 'aclose', None) or getattr(owner, 'close', None)
                           or getattr(owner, 'release', None))
                if cleanup is None:
                    continue
                task = self.tasks.get(id(owner))
                if task is not None and task.done():
                    self.observe(task)
                    if task.cancelled() or task.exception() is not None or task.result() is False:
                        task = None  # A subsequent explicit retry may repeat failed cleanup.
                if task is None:
                    async def invoke(function=cleanup):
                        if inspect.iscoroutinefunction(function):
                            result = await function()
                        else:
                            result = await asyncio.to_thread(function)
                        if inspect.isawaitable(result):
                            result = await result
                        return result
                    task = asyncio.create_task(invoke())
                    self.tasks[id(owner)] = task
                    task.add_done_callback(self.observe)
                if not task.done():
                    await asyncio.wait({task}, timeout=max(0, deadline - time.monotonic()))
                if task.done():
                    self.observe(task)
                    if (not task.cancelled() and task.exception() is None and task.result() is not False
                            and not getattr(owner, 'retained_owners', ())
                            and not getattr(owner, 'halted', False)):
                        self._remove(owner)
                    elif not task.cancelled() and task.exception() is None:
                        for child in getattr(owner, 'retained_owners', ()):
                            self.add(child, exclude=(owner,))
        return not self.owners and not self.tasks


def setting(config, name, default=None):
    return config.get(name, default) if isinstance(config, dict) else getattr(config, name, default)


def seconds(config, name, default):
    value = setting(config, name, default)
    if type(value) not in (int, float) or not math.isfinite(value) or not 0 < value <= 3600:
        raise PapError('BAD_REQUEST')
    return float(value)


def cancelled(event):
    return event is not None and event.is_set()


def progress(callback, phase):
    if callback:
        try:
            callback({'phase': phase, 'percentage': None})
        except Exception:
            pass


class ImageProvider:
    name = 'base'

    async def prepare(self, cancel_event=None):
        raise PapError('UNAVAILABLE')

    async def generate(self, params, on_progress=None, cancel_event=None):
        raise PapError('UNAVAILABLE')

    async def cancel(self):
        pass

    async def release(self):
        pass

    @property
    def retained_owners(self):
        return ()

    @property
    def halted(self):
        return False


class UnconfiguredProvider(ImageProvider):
    """Managed engine support is not installed or launched by this boundary."""

    def __init__(self, name):
        self.name = name


class HttpImageProvider(ImageProvider):
    def __init__(self, config, *, transport=None, client_factory=None, clock=time.monotonic,
                 sleep=asyncio.sleep, reference_reader=None):
        self.config, self.clock, self.sleep = config, clock, sleep
        self.reference_reader = reference_reader
        self.job_timeout = seconds(config, 'job_timeout_s', 180)
        self.health_timeout = seconds(config, 'health_timeout_s', 10)
        self.cleanup_timeout = seconds(config, 'cleanup_timeout_s', 2)
        self._transport, self._client_factory = transport, client_factory
        self._client = None
        self._tasks, self._responses = set(), set()
        self._internal_cancel = asyncio.Event()
        self._generation = None
        self._cleanup_failed = False
        self._escaped = CleanupOwners(exclude=(self,))

    @property
    def retained_owners(self):
        owners = list(self._tasks) + list(self._responses) + list(self._escaped.retained_owners)
        if self._cleanup_failed and self._client is not None:
            owners.append(self._client)
        return tuple(owners)

    @property
    def halted(self):
        return self._cleanup_failed or bool(self._escaped.retained_owners)

    def _check(self, deadline, event=None, *, internal=True):
        if cancelled(event) or internal and self._internal_cancel.is_set():
            raise PapError('CANCELLED')
        if self.clock() >= deadline:
            raise PapError('TIMEOUT')

    async def _perform(self, awaitable, deadline, event=None, *, internal=True,
                       cancel_on_error=True):
        task = asyncio.ensure_future(awaitable)
        self._tasks.add(task)
        task.add_done_callback(self._escaped.observe)
        wall_deadline = time.monotonic() + max(0, deadline - self.clock())
        try:
            while not task.done():
                self._check(deadline, event, internal=internal)
                if time.monotonic() >= wall_deadline:
                    raise PapError('TIMEOUT')
                await asyncio.wait({task}, timeout=min(0.025, max(0, deadline - self.clock())))
            self._check(deadline, event, internal=internal)
            if time.monotonic() >= wall_deadline:
                raise PapError('TIMEOUT')
            return task.result()
        except BaseException:
            if cancel_on_error and not task.done():
                task.cancel()
            raise
        finally:
            if task.done():
                self._tasks.discard(task)
                # Consume a late exception without making its private message public.
                if not task.cancelled():
                    self._escaped.observe(task)

    async def _get_client(self, deadline, event=None):
        if self._client is None:
            client = (self._client_factory() if self._client_factory else
                      httpx.AsyncClient(transport=self._transport, trust_env=False,
                                        follow_redirects=False, timeout=None))
            if inspect.isawaitable(client):
                async def adopt():
                    self._client = await client
                    return self._client
                return await self._perform(adopt(), deadline, event, cancel_on_error=False)
            self._client = client
        return self._client

    async def _request(self, method, url, deadline, event=None, *, limit=2 * 1024 * 1024,
                       json_body=None, files=None, data=None, headers=None, internal=True):
        self._check(deadline, event, internal=internal)
        client = await self._get_client(deadline, event)

        async def operation():
            response = await client.send(client.build_request(
                method, url, json=json_body, files=files, data=data, headers=headers),
                stream=True, follow_redirects=False)
            self._responses.add(response)
            try:
                if 300 <= response.status_code < 400:
                    raise PapError('FAILED')
                if response.status_code in (401, 403):
                    raise RejectedResponse('AUTH')
                if response.status_code == 429:
                    raise RejectedResponse('RATE_LIMIT')
                if response.status_code >= 400:
                    raise RejectedResponse('UNAVAILABLE' if response.status_code >= 500 else 'FAILED')
                length = response.headers.get('content-length')
                if length is not None and (not length.isdecimal() or int(length) > limit):
                    raise PapError('FAILED')
                body = bytearray()
                async for chunk in response.aiter_bytes():
                    self._check(deadline, event, internal=internal)
                    if len(body) + len(chunk) > limit:
                        raise PapError('FAILED')
                    body.extend(chunk)
                self._check(deadline, event, internal=internal)
                return bytes(body), response.headers.get('content-type', '').split(';')[0]
            finally:
                await response.aclose()
                self._responses.discard(response)

        try:
            return await self._perform(operation(), deadline, event, internal=internal)
        except (httpx.TimeoutException, TimeoutError):
            raise PapError('TIMEOUT') from None
        except (httpx.HTTPError, OSError):
            raise PapError('UNAVAILABLE') from None

    async def _json(self, method, url, deadline, event=None, **kwargs):
        body, _ = await self._request(method, url, deadline, event, **kwargs)
        try:
            result = json.loads(body, parse_constant=lambda _: (_ for _ in ()).throw(ValueError()))
            if type(result) is not dict:
                raise ValueError()
            return result
        except (ValueError, RecursionError, UnicodeError):
            raise PapError('FAILED') from None

    async def _reference(self, path, deadline, event):
        if self.reference_reader is None:
            raise PapError('BAD_REQUEST')
        # The controller owns the thread task until the actual read finishes.
        if inspect.iscoroutinefunction(self.reference_reader):
            read = self.reference_reader(path)
        else:
            read = asyncio.to_thread(self.reference_reader, path)
        result = await self._perform(read, deadline, event, cancel_on_error=False)
        if inspect.isawaitable(result):
            result = await self._perform(result, deadline, event, cancel_on_error=False)
        if type(result) is not bytes or not 0 < len(result) <= 20 * 1024 * 1024:
            raise PapError('BAD_REQUEST')
        return result

    async def _drain(self):
        deadline = self.clock() + self.cleanup_timeout
        wall_deadline = time.monotonic() + self.cleanup_timeout
        while self._tasks and self.clock() < deadline and time.monotonic() < wall_deadline:
            done = {task for task in self._tasks if task.done()}
            for task in done:
                if not task.cancelled():
                    self._escaped.observe(task)
            self._tasks.difference_update(done)
            if self._tasks:
                await asyncio.wait(self._tasks, timeout=min(0.025, max(0, deadline-self.clock())))
        if self._tasks:
            self._cleanup_failed = True
            raise PapError('CLEANUP', owners=self.retained_owners)
        for response in tuple(self._responses):
            try:
                await self._perform(response.aclose(), deadline, internal=False)
                self._responses.discard(response)
            except BaseException:
                self._cleanup_failed = True
                raise PapError('CLEANUP', owners=self.retained_owners) from None
        if self._escaped.retained_owners:
            self._cleanup_failed = True
            raise PapError('CLEANUP', owners=self.retained_owners)

    async def cancel(self):
        self._internal_cancel.set()
        generation = self._generation
        if generation is not None and generation is not asyncio.current_task():
            done, _ = await asyncio.wait({generation}, timeout=self.cleanup_timeout)
            if not done:
                self._cleanup_failed = True
                raise PapError('CLEANUP', owners=(generation, *self.retained_owners))
        await self._drain()

    async def release(self):
        try:
            await self.cancel()
        except PapError as error:
            if (error.code != 'CLEANUP' or not self._escaped.retained_owners
                    or self._tasks or self._responses):
                raise
            if not await self._escaped.close(self.cleanup_timeout):
                raise PapError('CLEANUP', owners=self.retained_owners) from None
            await self.cancel()
        if self._client is not None:
            try:
                await self._perform(self._client.aclose(), self.clock() + self.cleanup_timeout,
                                    internal=False)
                self._client = None
            except BaseException:
                self._cleanup_failed = True
                raise PapError('CLEANUP', owners=self.retained_owners) from None
        self._cleanup_failed = False
        self._escaped.confirmed.clear()


def create_image_provider(config, **kwargs):
    from .provider_resolver import ProviderResolver
    return ProviderResolver(config, **kwargs)
