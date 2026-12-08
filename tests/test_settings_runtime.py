"""Actual command/thread ownership, late saves and explicit provider checks."""

import asyncio
from contextlib import suppress
from copy import deepcopy
from threading import Event, get_ident
import time
from types import SimpleNamespace

import pytest

from amika.core.paths import AppPaths
from amika.providers.errors import ProviderCleanupError, ProviderError
from amika.settings.runtime import SettingsRuntime, SettingsRuntimeError
from amika.settings.schema import SettingsError, empty_settings
from amika.vision.camera_inventory import camera_fingerprint


class Progress:
    def __init__(self):
        self.state = {'schemaVersion': 1, 'language': 'id', 'avatarPath': '', 'completedSteps': []}
        self.threads = []

    def read(self):
        self.threads.append(get_ident())
        return deepcopy(self.state)

    def complete(self, step, **values):
        self.threads.append(get_ident())
        self.state.update(values)
        if step not in self.state['completedSteps']:
            self.state['completedSteps'].append(step)


class Service:
    def __init__(self):
        self.document = empty_settings()
        self.threads = []
        self.entered, self.release = Event(), Event()
        self.held = False
        self.failure = None
        self.saved = []

    def read(self):
        self.threads.append(get_ident())
        return deepcopy(self.document)

    def save_form(self, step, values, version):
        self.threads.append(get_ident())
        self.entered.set()
        if self.held:
            assert self.release.wait(3)
        if self.failure is not None:
            raise self.failure
        if version != self.document['version']:
            raise SettingsError('CONFLICT')
        for key, value in values.items():
            self.document.setdefault(key, {}).update(value)
        self.document['version'] += 1
        self.saved.append((step, deepcopy(values)))
        return deepcopy(self.document)

    def preview_form(self, step, values, version=None):
        self.threads.append(get_ident())
        document = self.read()
        document['profiles']['fixture'] = {'adapter': 'openaiCompatible', 'baseUrl': 'https://fixture.test/v1'}
        document['slots']['llm'] = {'profile': 'fixture', 'model': 'fixture'}
        return document, object()


class Handle:
    def __init__(self):
        self.closed = False
        self.calls = 0

    def close(self):
        self.calls += 1
        self.closed = True
        return True


class Registry:
    def __init__(self):
        self.requests = []
        self.closed = False
        self.close_calls = 0
        self.failure = None

    def get(self, slot):
        return self

    async def complete(self, request):
        self.requests.append(request)
        if self.failure:
            raise self.failure
        if request['cancel_event'].is_set():
            raise ProviderError('ABORTED')
        return {'text': 'connection fixture'}

    async def aclose(self):
        self.close_calls += 1
        self.closed = True


def runtime(tmp_path, *, registry_factory=None, **options):
    service, progress = Service(), Progress()
    owner = SettingsRuntime(AppPaths(tmp_path), service_factory=lambda paths: service,
                            progress_factory=lambda paths: progress,
                            registry_factory=registry_factory, **options)
    return owner, service, progress


def save(version=0):
    return {'step': 'language', 'values': {'ui': {'language': 'en'}},
            'expected_version': version, 'complete': True}


def wait_until(predicate, timeout=2):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(.005)
    assert predicate()


def test_constructor_is_inert_and_real_worker_storage_stays_off_caller(tmp_path):
    caller = get_ident()
    owner, service, progress = runtime(tmp_path)
    assert not service.threads and not progress.threads and not owner.ready and not list(tmp_path.iterdir())
    assert owner.submit('load').result(2)['document']['version'] == 0
    result = owner.submit('save', save()).result(2)
    assert result['document']['ui']['language'] == 'en'
    assert result['progress']['completedSteps'] == ['language']
    assert all(identity != caller for identity in service.threads + progress.threads)
    assert owner.ready and owner.shutdown(3) and not owner._worker._thread.is_alive()


def test_camera_discovery_is_explicit_and_returns_no_raw_device_id(tmp_path, monkeypatch):
    caller = get_ident()
    threads = []

    def discover():
        threads.append(get_ident())
        return (('Fixture camera', b'raw-camera-fixture'),)

    monkeypatch.setattr('amika.vision.camera_inventory._native_inventory', discover)
    owner, service, progress = runtime(tmp_path)
    try:
        owner.submit('load').result(2)
        assert not threads
        value = owner.submit('discover_cameras').result(2)
        assert value == (('Fixture camera', camera_fingerprint(b'raw-camera-fixture')),)
        assert len(threads) == 1 and threads[0] != caller
        assert service.document == empty_settings() and not service.saved
        assert not progress.state['completedSteps']
    finally:
        assert owner.shutdown(3)


def test_cancelled_admitted_save_finishes_once_and_refuses_replacement_until_reconciled(tmp_path):
    owner, service, progress = runtime(tmp_path, cleanup_timeout=.05)
    owner.submit('load').result(2)
    service.held = True
    pending = owner.submit('save', save())
    assert service.entered.wait(1)
    pending.cancel()
    wait_until(lambda: owner.halted)
    with pytest.raises(SettingsRuntimeError):
        owner.submit('save', save())
    assert not owner.close(0) and not service.saved and not progress.state['completedSteps']
    service.release.set()
    assert owner.shutdown(3)
    assert service.saved == [('language', {'ui': {'language': 'en'}})]
    assert service.document['version'] == 1 and progress.state['completedSteps'] == ['language']


def test_late_thread_error_owner_is_closed_before_retry_and_never_replayed(tmp_path):
    owner, service, progress = runtime(tmp_path, cleanup_timeout=.02)
    handle = Handle()
    try:
        owner.submit('load').result(2)
        owner.io_timeout = .02
        service.held = True
        service.failure = SettingsRuntimeError('CLEANUP', owners=(handle,))
        with pytest.raises(SettingsRuntimeError):
            owner.submit('save', save()).result(2)
        assert owner.halted and not handle.closed
        service.release.set()
        wait_until(lambda: not owner._io_tasks)
        assert handle in owner.retained_owners
        result = owner.submit('retry_cleanup').result(2)
        assert handle.closed and handle.calls == 1 and result['document']['version'] == 0
        assert not service.saved and not progress.state['completedSteps']
        assert owner.ready and owner.shutdown(3) and handle.calls == 1
    finally:
        service.release.set()
        owner.shutdown(3)


def test_invalid_progress_admission_never_commits_provider_form(tmp_path):
    owner, service, _ = runtime(tmp_path)
    owner.submit('load').result(2)
    with pytest.raises(SettingsError):
        owner.submit('save', {'step': 'providers', 'values': {}, 'expected_version': 0, 'complete': True}).result(2)
    assert not service.saved and service.document['version'] == 0
    assert owner.shutdown(3)


def test_provider_test_is_explicit_and_does_not_persist_draft(tmp_path):
    created, identities = [], []
    def factory(document, resolver):
        identities.append(get_ident())
        instance = Registry()
        created.append(instance)
        return instance
    owner, service, progress = runtime(tmp_path, registry_factory=factory)
    owner.submit('load').result(2)
    assert not created
    result = owner.submit('test', {'slot': 'llm', 'step': 'chat', 'values': {}}).result(2)
    assert result == {'available': True, 'code': None, 'slot': 'llm'}
    assert identities[0] != get_ident() and created[0].closed and created[0].close_calls == 1
    assert created[0].requests[0]['_nativeCleanup'] is True
    assert not service.saved and not progress.state['completedSteps']
    assert owner.shutdown(3) and created[0].close_calls == 1


def test_cancel_during_async_registry_acquisition_admits_no_provider_request(tmp_path):
    async def scenario():
        entered, released = asyncio.Event(), asyncio.Event()
        instance = Registry()
        async def factory(document, resolver):
            entered.set()
            await released.wait()
            return instance
        owner, _, _ = runtime(tmp_path, registry_factory=factory)
        await owner._handle(('load', {}))
        task = asyncio.create_task(owner._handle(('test', {'slot': 'llm', 'values': {}})))
        await entered.wait()
        owner.cancel_test()
        released.set()
        result = await task
        assert result['code'] == 'ABORTED' and not instance.requests
        assert instance.closed and instance.close_calls == 1
        assert await owner._handle(('close', {}))
    asyncio.run(scenario())


def test_expired_sync_factory_is_owned_off_loop_and_never_dispatches(tmp_path, monkeypatch):
    from amika.settings import runtime as runtime_module

    monotonic, offset = time.monotonic, [0.]
    monkeypatch.setattr(runtime_module, 'time', SimpleNamespace(
        monotonic=lambda: monotonic() + offset[0], sleep=time.sleep))
    instance, entered, release = Registry(), Event(), Event()
    def factory(document, resolver):
        entered.set()
        assert release.wait(3)
        return instance
    owner, _, _ = runtime(tmp_path, registry_factory=factory, cleanup_timeout=.02)
    try:
        owner.submit('load').result(2)
        pending = owner.submit('test', {'slot': 'llm', 'values': {}})
        assert entered.wait(1)
        assert not pending.done() and not instance.requests and not instance.closed
        responsive = Event()
        owner._worker._loop.call_soon_threadsafe(responsive.set)
        assert responsive.wait(1)
        # Expire the captured production deadline only after actual factory entry.
        offset[0] += owner.test_timeout + 1
        release.set()
        result = pending.result(2)
        assert result == {'available': False, 'code': 'TIMEOUT', 'slot': 'llm'}
        assert instance.closed and not instance.requests and instance.close_calls == 1
        assert owner.shutdown(3)
    finally:
        release.set()
        owner.shutdown(3)


def test_escaped_provider_handle_blocks_readiness_until_actual_close(tmp_path):
    instance, handle = Registry(), Handle()
    instance.failure = ProviderCleanupError(handle)
    owner, _, _ = runtime(tmp_path, registry_factory=lambda document, resolver: instance)
    owner.submit('load').result(2)
    with pytest.raises(SettingsRuntimeError):
        owner.submit('test', {'slot': 'llm', 'values': {}}).result(2)
    assert owner.halted and not handle.closed and handle in owner.retained_owners
    owner.submit('retry_cleanup').result(2)
    assert handle.closed and handle.calls == 1 and instance.close_calls == 1
    assert owner.ready and owner.shutdown(3)


def test_registry_cleanup_retry_reuses_actual_task_without_overlap(tmp_path):
    async def scenario():
        entered, release = asyncio.Event(), asyncio.Event()
        class Held(Registry):
            async def aclose(self):
                self.close_calls += 1
                entered.set()
                await release.wait()
                self.closed = True
        instance = Held()
        owner, _, _ = runtime(tmp_path, cleanup_timeout=.02)
        owner._registries.add(instance)
        assert not await owner._close_registry(instance)
        await entered.wait()
        assert not await owner._cleanup() and instance.close_calls == 1
        release.set()
        assert await owner._cleanup() and instance.closed and instance.close_calls == 1
        assert await owner._cleanup() and instance.close_calls == 1
    asyncio.run(scenario())


def test_cancelled_provider_parent_retains_resistant_child_and_late_handle(tmp_path):
    entered, cancelled, release = Event(), Event(), Event()
    handle = Handle()

    class Late(Registry):
        async def complete(self, request):
            self.requests.append(request)
            entered.set()
            try:
                while not release.is_set():
                    await asyncio.sleep(.005)
            except asyncio.CancelledError:
                cancelled.set()
                while not release.is_set():
                    await asyncio.sleep(.005)
            raise ProviderCleanupError(handle)

    instance = Late()
    owner, service, progress = runtime(tmp_path, registry_factory=lambda *args: instance,
                                       cleanup_timeout=.02)
    try:
        owner.submit('load').result(2)
        pending = owner.submit('test', {'slot': 'llm', 'values': {}})
        assert entered.wait(1)
        assert pending.cancel()
        assert cancelled.wait(1)
        wait_until(lambda: owner.halted and not owner._tests)
        assert owner._test_tasks and not instance.closed and not handle.closed
        with pytest.raises(SettingsRuntimeError) as error:
            owner.submit('retry_cleanup').result(2)
        assert error.value.code == 'CLEANUP'
        assert not instance.closed and not handle.closed and instance.close_calls == 0
        release.set()
        wait_until(lambda: not owner._test_tasks and not owner._io_tasks)
        assert handle in owner.retained_owners
        result = owner.submit('retry_cleanup').result(2)
        assert result['document']['version'] == 0 and not service.saved
        assert not progress.state['completedSteps']
        assert owner.ready and not owner.retained_owners
        assert instance.closed and instance.close_calls == 1
        assert handle.closed and handle.calls == 1
        assert owner.shutdown(3) and not owner._worker._thread.is_alive()
        assert instance.close_calls == 1 and handle.calls == 1
    finally:
        release.set()
        owner.shutdown(3)


def test_saturated_queue_shutdown_timeout_retains_worker_until_late_save_finishes(tmp_path):
    owner, service, progress = runtime(tmp_path, cleanup_timeout=.02)
    pending = None
    queued = []
    try:
        owner.submit('load').result(2)
        service.held = True
        pending = owner.submit('save', save())
        assert service.entered.wait(1)
        queued = [owner.submit('load') for _ in range(3)]
        assert not owner.close(0)
        assert not owner.shutdown(.025)
        assert owner._worker in owner.retained_owners and owner._worker._thread.is_alive()
        assert not service.saved and not progress.state['completedSteps']
        service.release.set()
        assert pending.result(2)['document']['version'] == 1
        for future in queued:
            with pytest.raises(SettingsRuntimeError) as error:
                future.result(2)
            assert error.value.code == 'CLOSED'
        assert owner.shutdown(3) and not owner._worker._thread.is_alive()
        assert not owner.retained_owners and not owner.halted
        assert service.saved == [('language', {'ui': {'language': 'en'}})]
        assert service.document['version'] == 1
        assert progress.state['completedSteps'] == ['language']
    finally:
        service.release.set()
        for future in ([pending] if pending is not None else []) + queued:
            with suppress(Exception):
                future.result(2)
        owner.shutdown(3)
