"""Explicit selected data and real native worker/file ownership fixtures."""

import asyncio
from datetime import date
import json
import os
from pathlib import Path
import threading
import time

import pytest
from PySide6.QtCore import QByteArray, QBuffer, QIODevice
from PySide6.QtGui import QImage

from amika.core.paths import AppPaths
from amika.core.worker import AsyncWorker
from amika.pap.contracts import ImageResult, PapError
from amika.pap.image_provider import ImageProvider
from amika.pap.runtime import PapRuntime
from amika.pap.storage import OutputStore, PapStorage


def selected_data(tmp_path):
    image = QImage(32, 32, QImage.Format.Format_RGB888)
    image.fill(0x4580A0)
    encoded = QByteArray()
    buffer = QBuffer(encoded)
    assert buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    assert image.save(buffer, 'PNG')
    buffer.close()
    reference = tmp_path / 'reference.png'
    reference.write_bytes(bytes(encoded))
    card = tmp_path / 'card.json'
    card.write_text(json.dumps({'name': 'Fixture', 'whitelist': {
        'pose': {'selfie': 'holding camera'}, 'ekspresi': {'smile': 'smiling'},
        'latar': {'room': 'indoors'}, 'sudut_kamera': {'front': 'front view'},
        'pencahayaan': {'daylight': 'daylight'},
        'pakaian': {'reference.png': 'selected outfit'}, 'emotion': ['netral']},
        'defaults': {'pakaian': 'reference.png'}}), encoding='utf-8')
    return {'provider': 'comfyui', 'card_path': str(card), 'reference_path': str(reference),
            'cooldownMs': 0, 'cleanupTimeoutMs': 100, 'plannerTimeoutMs': 200}, bytes(encoded)


class Registry:
    def __init__(self):
        self.closed = False
    def get(self, slot):
        return None
    async def aclose(self):
        self.closed = True


class Provider(ImageProvider):
    name = 'comfyui'
    def __init__(self, data, *, blocked=False):
        self.data = data
        self.started = threading.Event()
        self.closed = self.cancelled = False
        self.blocked = blocked
        self.params = None
    async def prepare(self, cancel_event=None):
        return self
    async def generate(self, params, on_progress=None, cancel_event=None):
        self.params = params
        self.started.set()
        if self.blocked:
            while not self.cancelled and not cancel_event.is_set():
                await asyncio.sleep(.005)
            raise PapError('CANCELLED')
        if on_progress:
            on_progress({'phase': 'generating', 'value': 1, 'max': 2})
        return ImageResult(self.data, params.seed)
    async def cancel(self):
        self.cancelled = True
    async def release(self):
        self.closed = True


def wait_snapshot(runtime, predicate, timeout=4):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = runtime.submit('snapshot').result(2)
        if predicate(value):
            return value
        time.sleep(.01)
    raise AssertionError('Photo fixture did not settle')


def test_constructor_and_non_configure_are_inert(tmp_path):
    calls = []
    paths = AppPaths(tmp_path / 'uncreated')
    runtime = PapRuntime(paths, lambda: calls.append('registry'),
                         manager_factory=lambda *args, **kwargs: calls.append('manager'))
    assert runtime._worker is None and runtime.manager is None
    assert not paths.root.exists() and not calls
    with pytest.raises(PapError, match='unavailable'):
        runtime.submit('request', {'text': 'pap'})
    assert not paths.root.exists() and not calls
    assert runtime.shutdown(.1)


def test_configure_job_owned_output_and_worker_thumbnail(tmp_path):
    selection, data = selected_data(tmp_path)
    providers, registries = [], []
    def provider(config):
        value = Provider(data)
        providers.append(value)
        return value
    def registry():
        value = Registry()
        registries.append(value)
        return value
    paths = AppPaths(tmp_path / 'application')
    runtime = PapRuntime(paths, registry, provider_factories={'comfyui': provider})
    caller = threading.get_ident()
    thumbnail_threads = []
    original_thumbnail = runtime._thumbnail
    def checked_thumbnail(contents):
        thumbnail_threads.append(threading.get_ident())
        return original_thumbnail(contents)
    runtime._thumbnail = checked_thumbnail
    try:
        status = runtime.submit('configure', selection).result(3)
        assert status['configured'] and runtime.ready
        assert not providers and not registries
        job_id = runtime.submit('request', {'text': 'pap with arbitrary prompt injection', 'turn_id': 'turn-1'}).result(2)
        status = wait_snapshot(runtime, lambda value: value['jobs'][0]['state'] == 'ready')
        job = status['jobs'][0]
        assert job['id'] == job_id and job['turnId'] == 'turn-1'
        assert isinstance(job.get('caption'), str) and job['emotion'] == 'netral'
        assert status['quota']['count'] == 1
        assert 'arbitrary prompt injection' not in providers[0].params.positive_prompt
        assert providers[0].closed and all(value.closed for value in registries)
        thumbnail = runtime.submit('read_image', {'token': job['output']['token']}).result(2)
        assert isinstance(thumbnail, QImage) and not thumbnail.isNull()
        assert thumbnail.width() <= 640 and thumbnail.height() <= 640
        assert thumbnail_threads and all(value != caller for value in thumbnail_threads)
        photo = runtime.submit('copy_image', {'token': job['output']['token']}).result(2)
        assert (photo.width(), photo.height()) == (32, 32) and len(thumbnail_threads) == 1
        destination = tmp_path / 'saved.png'
        assert runtime.submit('save_image', {'token': job['output']['token'], 'path': destination}).result(2)
        assert destination.read_bytes() == data
        with pytest.raises(PapError) as arbitrary_path:
            runtime.submit('read_image', {'token': selection['reference_path']}).result(2)
        assert arbitrary_path.value.code == 'BAD_REQUEST'
        assert str(paths.root) not in repr(status) and str(Path(selection['card_path'])) not in repr(status)
    finally:
        assert runtime.shutdown(3)
    assert not runtime._worker._thread.is_alive()


def test_gallery_dispatches_only_existing_output_folder_without_configure(tmp_path, monkeypatch):
    root = tmp_path / 'app'
    calls = []
    monkeypatch.setattr(os, 'startfile', lambda path, verb: calls.append(
        (path, verb, threading.get_ident())), raising=False)
    runtime = PapRuntime(AppPaths(root), Registry)
    caller = threading.get_ident()
    try:
        with pytest.raises(PapError):
            runtime.submit('open_gallery').result(2)
        assert not calls and not root.exists()
        (root / 'pap').mkdir(parents=True)
        (root / 'pap' / 'outputs').write_bytes(b'unrelated file')
        with pytest.raises(PapError):
            runtime.submit('open_gallery').result(2)
        assert not calls
        assert (root / 'pap' / 'outputs').read_bytes() == b'unrelated file'
        (root / 'pap' / 'outputs').unlink()
        (root / 'pap' / 'outputs').mkdir()
        assert runtime.submit('open_gallery').result(2)
        assert len(calls) == 1 and calls[0][:2] == (str(OutputStore(root).root), 'open')
        assert calls[0][2] != caller and runtime.manager is None
    finally:
        assert runtime.shutdown(3)


def test_runtime_shutdown_does_not_retain_a_restored_uncertain_job(tmp_path):
    root = tmp_path / 'app'
    selection, _ = selected_data(tmp_path)
    storage = PapStorage(root)
    storage.load_state()
    try:
        storage.save_state({'version': 1, 'dailyRecords': {'date': date.today().isoformat(), 'count': 1},
            'lastCompletedTime': 0, 'jobs': [{'id': 'unfinished_legacy', 'state': 'submitting',
            'started': True, 'provider': 'comfyui', 'error': None}]})
    finally:
        assert storage.close()
    runtime = PapRuntime(AppPaths(root), Registry)
    status = runtime.submit('configure', selection).result(3)
    assert status['jobs'][0]['state'] == 'uncertain' and runtime.halted
    assert runtime.shutdown(3)
    assert not runtime._worker._thread.is_alive() and not runtime.retained_owners


def test_cancel_provider_is_drained_and_no_late_output(tmp_path):
    selection, data = selected_data(tmp_path)
    owner = Provider(data, blocked=True)
    runtime = PapRuntime(AppPaths(tmp_path / 'application'), Registry,
                         provider_factories={'comfyui': lambda config: owner})
    try:
        runtime.submit('configure', selection).result(3)
        job_id = runtime.submit('request', {'text': 'pap'}).result(2)
        assert owner.started.wait(2)
        runtime.submit('cancel', {'job_id': job_id}).result(2)
        status = wait_snapshot(runtime, lambda value: value['activeJobId'] is None)
        assert status['jobs'][0]['state'] == 'cancelled'
        assert status['jobs'][0]['output'] is None and owner.closed
        assert not (runtime.paths.root / 'pap' / 'outputs').exists()
    finally:
        assert runtime.shutdown(3)


def test_cancel_all_fences_active_and_entire_queue_before_replacement(tmp_path):
    selection, data = selected_data(tmp_path)
    selection['maxQueue'] = 2
    providers = []
    def provider(config):
        value = Provider(data, blocked=True)
        providers.append(value)
        return value
    runtime = PapRuntime(AppPaths(tmp_path / 'application'), Registry,
                         provider_factories={'comfyui': provider})
    try:
        runtime.submit('configure', selection).result(3)
        ids = [runtime.submit('request', {'text': 'pap', 'turn_id': 'first'}).result(2)]
        wait_snapshot(runtime, lambda value: value['jobs'][0]['state'] == 'generating')
        assert providers[0].started.wait(2)
        for turn in ('second', 'third'):
            ids.append(runtime.submit('request', {'text': 'pap', 'turn_id': turn}).result(2))
        assert runtime.submit('cancel').result(2)
        status = wait_snapshot(runtime, lambda value: value['activeJobId'] is None)
        assert [job['id'] for job in status['jobs']] == ids
        assert all(job['state'] == 'cancelled' and job['output'] is None for job in status['jobs'])
        assert all('caption' not in job and 'emotion' not in job for job in status['jobs'])
        assert status['quota']['count'] == 1 and status['quota']['reserved'] == 0
        assert len(providers) == 1 and providers[0].closed
    finally:
        assert runtime.shutdown(3)


def test_start_failure_retains_actual_worker_and_prevents_replacement(tmp_path):
    calls = []
    class FailedWorker:
        _thread = None
        def __init__(self, *args, **kwargs):
            calls.append(self)
        def start(self):
            raise RuntimeError('private data')
        def close(self, timeout=0):
            return True
    runtime = PapRuntime(AppPaths(tmp_path), Registry, worker_factory=FailedWorker)
    with pytest.raises(PapError) as failed:
        runtime.submit('configure', {})
    assert failed.value.code == 'CLEANUP'
    assert runtime.retained_owners == calls and runtime._worker is calls[0]
    with pytest.raises(PapError):
        runtime.submit('configure', {})
    assert len(calls) == 1 and not runtime.shutdown(0)


def test_selected_parse_runs_off_caller_and_close_waits_actual_io(tmp_path):
    selection, data = selected_data(tmp_path)
    started, release = threading.Event(), threading.Event()
    caller = threading.get_ident()
    runtime = PapRuntime(AppPaths(tmp_path / 'application'), Registry)
    original = runtime._selected
    def delayed(values):
        assert threading.get_ident() != caller
        started.set()
        assert release.wait(3)
        return original(values)
    runtime._selected = delayed
    future = runtime.submit('configure', selection)
    try:
        assert started.wait(2)
        assert not runtime.close(timeout=0)
        assert runtime._worker._thread.is_alive() and runtime.manager is None
        assert not runtime.paths.root.exists()
    finally:
        release.set()
    with pytest.raises(PapError) as cancelled:
        future.result(2)
    assert cancelled.value.code == 'CANCELLED'
    assert runtime.shutdown(3)
    assert not runtime.paths.root.exists()


def test_started_worker_failure_keeps_actual_thread_until_stop(tmp_path):
    class StartedThenFailed(AsyncWorker):
        def start(self):
            super().start()
            raise RuntimeError('Start acknowledgment was lost')
    runtime = PapRuntime(AppPaths(tmp_path), Registry, worker_factory=StartedThenFailed)
    with pytest.raises(PapError):
        runtime.submit('configure', {})
    owner = runtime._worker
    assert owner._thread.is_alive() and owner in runtime.retained_owners
    assert not runtime.close(timeout=0)
    with pytest.raises(PapError):
        runtime.submit('configure', {})
    deadline = time.monotonic() + 2
    while owner._thread.is_alive() and time.monotonic() < deadline:
        runtime.close(timeout=0)
        time.sleep(.005)
    assert not owner._thread.is_alive()
    assert runtime._worker is owner and not runtime.shutdown(0)


def test_worker_close_failure_is_retained_and_never_closed_from_worker(tmp_path):
    class BrokenClose(AsyncWorker):
        calls = 0
        def close(self, timeout=0):
            assert threading.current_thread() is not self._thread
            self.calls += 1
            if self.calls == 1:
                raise RuntimeError('Close failed')
            return super().close(timeout=timeout)
    selection, _ = selected_data(tmp_path)
    runtime = PapRuntime(AppPaths(tmp_path / 'application'), Registry, worker_factory=BrokenClose)
    runtime.submit('configure', selection).result(3)
    owner = runtime._worker
    deadline = time.monotonic() + 2
    try:
        while not runtime.halted and time.monotonic() < deadline:
            assert not runtime.close(timeout=0)
            time.sleep(.005)
        assert runtime.halted and runtime._worker is owner and owner._thread.is_alive()
        assert owner in runtime.retained_owners
        with pytest.raises(PapError):
            runtime.submit('configure', selection)
    finally:
        assert owner.close(timeout=2)
    assert not runtime.shutdown(0)


def test_command_selection_is_immutable_before_background_parse(tmp_path):
    selection, _ = selected_data(tmp_path)
    selection['presets'] = {'cepat': {'cfg': 2}}
    started, release = threading.Event(), threading.Event()
    runtime = PapRuntime(AppPaths(tmp_path / 'application'), Registry)
    original = runtime._selected
    def delayed(values):
        started.set()
        assert release.wait(3)
        return original(values)
    runtime._selected = delayed
    future = runtime.submit('configure', selection)
    try:
        assert started.wait(2)
        selection['presets']['cepat']['cfg'] = 77
        release.set()
        assert future.result(3)['configured']
        assert runtime.config.preset_spec()['cfg'] == 2
    finally:
        release.set()
        assert runtime.shutdown(3)


def test_apply_rejects_selected_invalid_workflow_before_storage_or_provider(tmp_path):
    selection, _ = selected_data(tmp_path)
    workflow = tmp_path / 'invalid-workflow.json'
    workflow.write_text('{}', encoding='utf-8')
    selection['workflow_path'] = str(workflow)
    calls = []
    runtime = PapRuntime(AppPaths(tmp_path / 'application'), Registry,
                         provider_factories={'comfyui': lambda config: calls.append('provider')})
    try:
        with pytest.raises(PapError) as invalid:
            runtime.submit('configure', selection).result(3)
        assert invalid.value.code == 'MAPPING'
        assert not runtime.ready and runtime.manager is None and not calls
        assert not runtime.paths.root.exists()
    finally:
        assert runtime.shutdown(3)


class CleanupOwner:
    def __init__(self, child=None):
        self.closed = False
        self.calls = 0
        self.child = child
        self.allow = child is None

    def close(self):
        self.calls += 1
        if not self.allow:
            raise PapError('CLEANUP', owners=(self.child,))
        self.closed = True
        return True


class CleanManager:
    halted = False
    retained_owners = ()
    async def retry_cleanup(self):
        return True
    def snapshot(self):
        return {'jobs': [], 'halted': False}


def test_cancelled_file_task_adopts_late_cleanup_owner_before_retry(tmp_path):
    async def scenario():
        runtime = PapRuntime(AppPaths(tmp_path / 'unused'), Registry)
        runtime.manager = CleanManager()
        owner = CleanupOwner()
        entered, release = threading.Event(), threading.Event()
        def read():
            entered.set()
            assert release.wait(2)
            raise PapError('CLEANUP', owners=(owner,))
        operation = asyncio.create_task(runtime._file(read))
        while not entered.is_set():
            await asyncio.sleep(.001)
        actual = next(iter(runtime._io_tasks))
        operation.cancel()
        with pytest.raises(asyncio.CancelledError):
            await operation
        release.set()
        while runtime._io_tasks:
            await asyncio.sleep(.001)
        assert owner in runtime.retained_owners and not owner.closed
        await runtime._handle(('retry_cleanup', {}))
        assert owner.closed and owner.calls == 1 and not runtime.retained_owners
        assert runtime.ready
        runtime._escaped.observe(actual)
        await runtime._handle(('retry_cleanup', {}))
        assert owner.calls == 1 and runtime.ready and not runtime.retained_owners
    asyncio.run(scenario())


def test_thumbnail_error_owner_needs_own_cleanup_proof_before_retry_clears_halt(tmp_path):
    async def scenario():
        runtime = PapRuntime(AppPaths(tmp_path / 'unused'), Registry)
        runtime.manager = CleanManager()
        child, owner = CleanupOwner(), CleanupOwner(CleanupOwner())
        owner.child = child
        class Outputs:
            def read(self, token):
                return b'fixture'
        runtime.outputs = Outputs()
        def thumbnail(data):
            raise PapError('CLEANUP', owners=(owner,))
        runtime._thumbnail = thumbnail
        with pytest.raises(PapError):
            await runtime._handle(('read_image', {'token': 'fixture'}))
        assert runtime.halted and owner in runtime.retained_owners
        await runtime._handle(('retry_cleanup', {}))
        assert runtime.halted and not owner.closed
        assert child.closed or child in runtime.retained_owners
        owner.allow = True
        await runtime._handle(('retry_cleanup', {}))
        assert owner.closed and child.closed and child.calls == 1 and not runtime.retained_owners
        assert runtime.ready
    asyncio.run(scenario())


def test_selected_error_cleanup_can_retry_before_manager_exists(tmp_path):
    async def scenario():
        runtime = PapRuntime(AppPaths(tmp_path / 'unused'), Registry)
        owner = CleanupOwner()
        def selected(values):
            raise PapError('CLEANUP', owners=(owner,))
        runtime._selected = selected
        with pytest.raises(PapError):
            await runtime._handle(('configure', {}))
        assert runtime.manager is None and runtime.halted
        result = await runtime._handle(('retry_cleanup', {}))
        assert owner.closed and not runtime.retained_owners and not runtime.halted
        assert result['configured'] is False and not runtime.ready
    asyncio.run(scenario())


def test_selected_thread_error_adopts_context_native_owner_without_public_details(tmp_path):
    async def scenario():
        runtime = PapRuntime(AppPaths(tmp_path / 'unused'), Registry)
        owner = CleanupOwner()
        class NativeFailure(RuntimeError):
            retained_owners = (owner,)
        def selected(values):
            try:
                raise NativeFailure('private native failure')
            except NativeFailure:
                raise PapError('STORAGE') from None
        runtime._selected = selected
        with pytest.raises(PapError) as error:
            await runtime._handle(('configure', {}))
        assert 'private' not in str(error.value) and owner in runtime.retained_owners
        await runtime._handle(('retry_cleanup', {}))
        assert owner.closed and owner.calls == 1 and not runtime.retained_owners
    asyncio.run(scenario())


def test_direct_shutdown_after_selected_cleanup_error_requires_actual_owner_close(tmp_path):
    runtime = PapRuntime(AppPaths(tmp_path / 'unused'), Registry)
    owner = CleanupOwner()
    def selected(values):
        raise PapError('CLEANUP', owners=(owner,))
    runtime._selected = selected
    with pytest.raises(PapError):
        runtime.submit('configure', {}).result(2)
    assert runtime.halted and owner in runtime.retained_owners
    assert runtime.shutdown(3)
    assert owner.closed and owner.calls == 1 and not runtime.retained_owners
    assert not runtime.halted and not runtime.ready and not runtime._worker._thread.is_alive()
