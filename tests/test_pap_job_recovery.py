"""Explicit-root durable quota/recovery and real file-task ownership regressions."""

import asyncio
from copy import deepcopy
from datetime import datetime
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time

import pytest

from amika.pap.contracts import GenerationParams, ImageOutput, ImageResult, PapError, ScenePlan
from amika.pap.job_manager import JobManager
from amika.pap.storage import OutputStore, PapStorage


PLAN = ScenePlan(GenerationParams('fixture portrait'))


class Resolver:
    name = 'sdcpp'

    def __init__(self, failure=None):
        self.failure = failure
        self.calls = 0

    async def prepare(self, cancel_event=None):
        return True

    async def generate(self, params, on_progress=None, cancel_event=None):
        self.calls += 1
        if self.failure:
            raise self.failure
        return ImageResult(b'fixture', timings={'generateMs': 2000})

    async def cancel(self):
        pass

    async def release(self):
        pass


async def publish(result, identity):
    return ImageOutput('b' * 32 + '.png', 32, 32)


def config(**overrides):
    return {'dailyLimit': 5, 'cooldownMs': 0, 'maxQueue': 1,
            'health_timeout_s': 0.5, 'cleanup_timeout_s': 0.25, **overrides}


async def finish(manager, identity):
    await asyncio.wait_for(asyncio.shield(manager._jobs[identity].task), 2)


async def assert_native_closed(manager):
    started = time.monotonic()
    closed = await manager.close()
    if closed:
        return
    task = manager._storage_close_task
    details = {'closeElapsedMs': round((time.monotonic() - started) * 1000),
               'snapshot': manager.snapshot(),
               'ownerTypes': [type(owner).__name__ for owner in manager.retained_owners],
               'closeTaskDone': task.done() if task is not None else None,
               'storageCleanupFailed': manager.storage._cleanup_failed,
               'storageStackHeld': manager.storage._stack is not None}
    if task is not None:
        if not task.done():
            await asyncio.wait({task}, timeout=2)
        details['actualCloseTaskDone'] = task.done()
        if task.done() and not task.cancelled():
            error = task.exception()
            details['actualCloseResult'] = task.result() if error is None else type(error).__name__
    details['remainingOwnerTypes'] = [type(owner).__name__ for owner in manager.retained_owners]
    assert closed, details


def seed(root, state):
    storage = PapStorage(root)
    storage.load_state()
    storage.save_state(state)
    assert storage.close()


def valid_state(**overrides):
    today = datetime.now().date().isoformat()
    return {'version': 1, 'lastCompletedTime': 0,
            'dailyRecords': {'date': today, 'count': 1}, 'jobs': [], 'eta': {}, **overrides}


def test_real_native_store_success_quota_cooldown_eta_survive_restart(tmp_path):
    async def scenario():
        now = [datetime(2026, 11, 15, 12).timestamp()]
        resolver = Resolver()
        manager = JobManager(tmp_path, config(cooldownMs=60000), lambda: resolver,
                             publisher=publish, clock=lambda: now[0])
        await manager.open()
        identity = await manager.submit_job(PLAN)
        await finish(manager, identity)
        assert manager.snapshot()['quota']['count'] == 1
        assert await manager.close()
        restarted = JobManager(tmp_path, config(cooldownMs=60000), lambda: resolver,
                               clock=lambda: now[0])
        await restarted.open()
        assert restarted.snapshot()['quota']['count'] == 1
        assert restarted._eta.estimate('cepat', 'sdcpp') == 2
        assert restarted.snapshot()['jobs'][0]['output'] == {
            'token': 'b' * 32 + '.png', 'width': 32, 'height': 32, 'seed': None}
        with pytest.raises(PapError) as caught:
            restarted.try_admit()
        assert caught.value.code == 'COOLDOWN'
        now[0] += 61
        assert restarted.try_admit().id != identity
        assert await restarted.close()
    asyncio.run(scenario())


def test_failed_started_quota_persists_without_success_eta(tmp_path):
    async def scenario():
        resolver = Resolver(PapError('FAILED'))
        manager = JobManager(tmp_path, config(dailyLimit=1), lambda: resolver, publisher=publish)
        await manager.open()
        identity = await manager.submit_job(PLAN)
        await finish(manager, identity)
        assert await manager.close()
        restarted = JobManager(tmp_path, config(dailyLimit=1), lambda: Resolver())
        await restarted.open()
        with pytest.raises(PapError) as caught:
            restarted.try_admit()
        assert caught.value.code == 'DAILY_LIMIT'
        assert restarted._eta.estimate('cepat', 'sdcpp') is None
        assert not restarted.halted
        assert await restarted.close()
    asyncio.run(scenario())


def test_started_recovery_is_uncertain_unstarted_jobs_refund_never_replay(tmp_path):
    state = valid_state(jobs=[
        {'id': 'accepted_job', 'turnId': 'turn_1', 'state': 'submitting', 'started': True,
         'provider': 'comfyui', 'error': None, 'submission': {'promptId': 'accepted_prompt'}},
        {'id': 'queued_job', 'state': 'queued', 'started': False,
         'provider': None, 'error': None},
        {'id': 'planning_job', 'state': 'planning', 'started': False,
         'provider': None, 'error': None},
    ])
    seed(tmp_path, state)
    async def scenario():
        resolver = Resolver()
        manager = JobManager(tmp_path, config(), lambda: resolver)
        await manager.open()
        status = manager.snapshot()
        assert status['quota']['count'] == 1 and status['quota']['reserved'] == 0
        assert [job['state'] for job in status['jobs']] == ['uncertain', 'cancelled', 'cancelled']
        assert manager.halted and manager.retained_owners and not resolver.calls
        assert manager._jobs['accepted_job'].submission == {'promptId': 'accepted_prompt'}
        assert 'accepted_prompt' not in json.dumps(status)
        assert not await manager.retry_cleanup()
        assert not await manager.reconcile('accepted_job')
        with pytest.raises(PapError) as caught:
            manager.try_admit()
        assert caught.value.code == 'CLEANUP'
        # This is backend evidence supplied by a fixture, never a UI retry acknowledgement.
        assert await manager.reconcile('accepted_job', 'failed', cleanup_confirmed=True)
        assert not manager.halted and manager.snapshot()['quota']['count'] == 1
        assert await manager.close()
        restarted = JobManager(tmp_path, config(), lambda: resolver)
        await restarted.open()
        assert not restarted.halted and restarted.snapshot()['quota']['count'] == 1
        assert not resolver.calls
        assert await restarted.close()
    asyncio.run(scenario())


@pytest.mark.parametrize('submission', [None, {'promptId': 'legacy_prompt'}])
def test_restored_uncertain_job_without_recovery_identity_can_close_and_reopen(tmp_path, submission):
    job = {'id': 'interrupted_job', 'state': 'submitting', 'started': True,
           'provider': 'comfyui', 'error': None}
    if submission is not None:
        job['submission'] = submission
    seed(tmp_path, valid_state(jobs=[job]))

    def resolver():
        pytest.fail('An ambiguous job must not prepare a provider.')

    async def scenario():
        for _ in range(2):
            manager = JobManager(tmp_path, config(), resolver)
            await manager.open()
            status = manager.snapshot()
            assert status['jobs'][0]['state'] == 'uncertain'
            assert status['quota']['count'] == 1
            assert manager._jobs['interrupted_job'].submission == submission
            assert not await manager.retry_cleanup()
            with pytest.raises(PapError) as caught:
                manager.try_admit()
            assert caught.value.code == 'CLEANUP'
            assert await manager.close()

    asyncio.run(scenario())


@pytest.mark.parametrize('scenario', ['acknowledged', 'lost_ack', 'changed_endpoint',
                                     'unrelated_history', 'discard', 'already_published'])
def test_external_comfy_restart_reconciles_once_without_resubmission(tmp_path, scenario):
    from hashlib import sha256
    import httpx
    from PySide6.QtCore import QBuffer, QIODevice
    from PySide6.QtGui import QImage
    from amika.pap.provider_resolver import ProviderResolver
    from amika.pap.providers.comfyui import ComfyUiProvider

    image = QImage(16, 8, QImage.Format.Format_RGB32)
    image.fill(0)
    buffer = QBuffer()
    assert buffer.open(QIODevice.OpenModeFlag.WriteOnly) and image.save(buffer, 'PNG')
    data = bytes(buffer.data())
    buffer.close()
    endpoint = 'http://127.0.0.1:8188'
    prompt_id, job_id = 'accepted-prompt', 'original_job'
    metadata = {'endpoint': sha256(endpoint.encode()).hexdigest(), 'clientId': 'a' * 32,
                'saveNode': '10', 'prefix': 'Amika_' + 'b' * 32, 'seed': 4242}
    if scenario != 'lost_ack':
        metadata['promptId'] = prompt_id
    job = {'id': job_id, 'state': 'publishing' if scenario == 'already_published' else 'generating',
           'started': True, 'provider': 'comfyui', 'error': None, 'submission': metadata}
    seed(tmp_path, valid_state(jobs=[job]))
    calls = []

    def response(request):
        calls.append((request.method, request.url.path, request.url.query))
        assert request.method == 'GET'
        if request.url.path.startswith('/history'):
            client = 'c' * 32 if scenario == 'unrelated_history' else metadata['clientId']
            return httpx.Response(200, json={prompt_id: {
                'prompt': [0, prompt_id, {}, {'client_id': client}, ['10']],
                'status': {'status_str': 'success', 'completed': True},
                'outputs': {'10': {'images': [{'filename': metadata['prefix'] + '_00001_.png',
                                                'type': 'output', 'subfolder': ''}]}},
            }})
        assert request.url.path == '/view'
        return httpx.Response(200, content=data, headers={'content-type': 'image/png'})

    async def check():
        outputs = OutputStore(tmp_path)
        if scenario == 'already_published':
            saved = await asyncio.to_thread(outputs.publish, ImageResult(data, seed=4242), job_id)
        else:
            saved = None
        cfg = config(provider='comfyui', cleanup_timeout_s=2,
                     comfy_url=endpoint if scenario != 'changed_endpoint' else 'http://127.0.0.1:8199')

        async def native_publish(result, identity):
            return await asyncio.to_thread(outputs.publish, result, identity)

        async def recover_output(identity, image_seed):
            return await asyncio.to_thread(outputs.recover, identity, image_seed)

        def resolver():
            return ProviderResolver(cfg, factories={'comfyui': lambda options: ComfyUiProvider(
                options, transport=httpx.MockTransport(response))})

        for attempt in range(2):
            manager = JobManager(tmp_path, cfg, resolver, publisher=native_publish,
                                 recover_output=recover_output)
            await manager.open()
            prior = manager.snapshot()
            assert prior['quota']['count'] == 1
            assert metadata['clientId'] not in json.dumps(prior)
            if scenario == 'discard' and attempt == 0:
                assert await manager.cancel(job_id)
                assert await manager.close()
                continue
            assert await manager.retry_cleanup() is (scenario not in ('changed_endpoint', 'unrelated_history'))
            final = manager.snapshot()
            result = final['jobs'][0]
            if scenario in ('changed_endpoint', 'unrelated_history'):
                assert result['state'] == 'uncertain' and result['output'] is None
            elif scenario == 'discard':
                assert result['state'] == 'cancelled' and result['output'] is None
            else:
                assert result['state'] == 'ready' and result['output']['seed'] == 4242
                if saved is not None:
                    assert result['output']['token'] == saved.token
                assert await asyncio.to_thread(outputs.read, result['output']['token']) == data
            assert final['quota']['count'] == 1
            assert await manager.close()
        images = list((tmp_path / 'pap' / 'outputs').glob('*.png'))
        assert len(images) == (0 if scenario in ('changed_endpoint', 'unrelated_history', 'discard') else 1)
        expected = {
            'acknowledged': ['/history/accepted-prompt', '/view'],
            'lost_ack': ['/history', '/view'],
            'changed_endpoint': [],
            'unrelated_history': ['/history/accepted-prompt'] * 2,
            'discard': ['/history/accepted-prompt'],
            'already_published': [],
        }
        assert [call[1] for call in calls] == expected[scenario]
        if scenario == 'lost_ack':
            assert calls[0][2] == b'max_items=64'

    asyncio.run(check())


def test_native_writer_lock_reopens_after_abrupt_child_exit(tmp_path):
    seed(tmp_path, valid_state())
    root = tmp_path / 'pap'
    lock = root / 'writer.lock'
    child = subprocess.run([sys.executable, '-B', '-c',
        'from pathlib import Path; from amika.memory.store import _lease; import os, sys\n'
        'with _lease(Path(sys.argv[1])): os._exit(77)', str(lock)],
        capture_output=True, timeout=15)
    assert child.returncode == 77, child.stderr
    assert lock.is_file()
    storage = PapStorage(tmp_path)
    try:
        assert storage.load_state()['dailyRecords']['count'] == 1
    finally:
        assert storage.close()
    assert not lock.exists()


@pytest.mark.parametrize('scenario, expected', [
    ('saved', 'ready'), ('changed_folder', 'ready'), ('legacy_folder', 'ready'),
    ('lost', 'failed'), ('cancelled', 'cancelled'),
    ('foreign', 'uncertain'), ('replaced', 'uncertain'), ('partial', 'uncertain'),
    ('published_live', 'uncertain'), ('published_dead', 'ready'), ('published_unknown', 'uncertain'),
])
def test_managed_restart_reads_only_dead_bound_work_without_relaunch(tmp_path, monkeypatch, scenario, expected):
    from io import BytesIO
    from types import SimpleNamespace
    from PIL import Image, PngImagePlugin
    from amika.pap import managed_recovery
    from amika.pap.provider_resolver import ProviderResolver
    from amika.pap.providers.managed import ComfyUiManagedProvider

    storage = tmp_path
    if scenario in ('saved', 'changed_folder', 'legacy_folder'):
        from amika.core.paths import AppPaths
        from amika.settings.service import SettingsService

        settings = SettingsService(AppPaths(tmp_path))
        if scenario != 'legacy_folder':
            storage = tmp_path / 'custom-models'
            settings.set_engine_storage_dir(str(storage), 0)
    work = storage / '.engines' / 'cu' / ('a' * 32)
    output = work / 'output'
    output.mkdir(parents=True)
    service = SimpleNamespace(work=work, process=SimpleNamespace(identity=lambda: SimpleNamespace(
        pid=10, created=20)))
    prefix = 'Amika_' + 'b' * 32
    graph = {'10': {'class_type': 'SaveImage', 'inputs': {'filename_prefix': prefix}},
             '8': {'class_type': 'KSampler', 'inputs': {'denoise': 1, 'seed': 2**53 + 1}}}
    save = {'id': '10', 'fields': {'filenamePrefix': 'filename_prefix'}}
    identity = managed_recovery.capture_managed_identity(tmp_path, service, graph, save, prefix, 42)

    def state(owner):
        assert (owner.pid, owner.created) == (10, 20)
        if scenario == 'published_unknown':
            raise RuntimeError('Unable to verify the process.')
        return 'live' if scenario == 'published_live' else 'dead'

    def never_launch(*_args):
        pytest.fail('Recovery tried to start ComfyUI.')

    monkeypatch.setattr(managed_recovery, '_owner_state', state)
    monkeypatch.setattr(ComfyUiManagedProvider, '_launch', never_launch)
    with pytest.raises(PapError, match='invalid'):
        managed_recovery.recover_managed_output(tmp_path, {**identity, 'prefix': '../../other'}, False)
    metadata = PngImagePlugin.PngInfo()
    embedded = deepcopy(graph)
    embedded['8']['inputs']['denoise'] = 1.0
    embedded['8']['is_changed'] = ['runtime-cache-key']
    if scenario == 'foreign':
        embedded['8']['inputs']['seed'] = 2**53
    metadata.add_text('prompt', json.dumps(embedded))
    with BytesIO() as buffer:
        Image.new('RGB', (16, 8), 'blue').save(buffer, format='PNG', pnginfo=metadata)
        data = buffer.getvalue()
    if scenario == 'replaced':
        output.rename(work / 'moved')
        output.mkdir()
    if scenario in ('saved', 'changed_folder', 'legacy_folder', 'cancelled', 'foreign', 'replaced', 'partial'):
        (output / (prefix + '_00001_.png')).write_bytes(data[:-4] if scenario == 'partial' else data)
    if scenario in ('changed_folder', 'legacy_folder'):
        if scenario == 'legacy_folder':
            identity.pop('storageSha256', None)
        assert str(storage) not in json.dumps(identity)
        settings.set_engine_storage_dir(str(tmp_path / 'elsewhere'), settings.read()['version'])
        assert managed_recovery.recover_managed_output(tmp_path, identity, False) is None
        settings.set_engine_storage_dir(str(storage), settings.read()['version'])
    job_id = 'managed_job'
    job = {'id': job_id, 'state': 'generating', 'started': True, 'provider': 'comfyui-managed',
           'error': None, 'submission': {**identity, 'promptId': 'accepted'}}
    seed(tmp_path, valid_state(jobs=[job]))

    async def check():
        cfg = config(provider='comfyui-managed', cleanup_timeout_s=2)
        outputs = OutputStore(tmp_path)
        if scenario.startswith('published_'):
            await asyncio.to_thread(outputs.publish, ImageResult(data, seed=42), job_id)

        async def publish_for_job(result, job):
            return await asyncio.to_thread(outputs.publish, result, job)

        async def previously_published(job, image_seed):
            return await asyncio.to_thread(outputs.recover, job, image_seed)

        def resolver():
            return ProviderResolver(cfg, factories={'comfyui-managed': lambda options:
                                    ComfyUiManagedProvider(options, data_root=tmp_path)})

        for _ in range(2):
            manager = JobManager(tmp_path, cfg, resolver, publisher=publish_for_job,
                                 recover_output=previously_published)
            await manager.open()
            if scenario == 'cancelled' and manager.snapshot()['jobs'][0]['state'] == 'uncertain':
                assert await manager.cancel(job_id)
            assert await manager.retry_cleanup() is (expected != 'uncertain')
            status = manager.snapshot()
            assert status['quota']['count'] == 1
            assert status['jobs'][0]['state'] == expected
            if expected == 'ready':
                token = status['jobs'][0]['output']['token']
                assert await asyncio.to_thread(outputs.read, token) == data
            assert await manager.close()
        assert len(list(outputs.root.glob('*.png'))) == int(expected == 'ready' or scenario.startswith('published_'))

    asyncio.run(check())


def test_local_date_midnight_reset_and_active_reservations_are_still_atomic(tmp_path):
    now = [datetime(2026, 11, 15, 23, 59, 59).timestamp()]
    seed(tmp_path, valid_state(dailyRecords={'date': '2026-11-15', 'count': 1}))
    async def scenario():
        manager = JobManager(tmp_path, config(dailyLimit=1), lambda: Resolver(), clock=lambda: now[0])
        await manager.open()
        with pytest.raises(PapError) as caught:
            manager.try_admit()
        assert caught.value.code == 'DAILY_LIMIT'
        now[0] += 2
        admission = manager.try_admit()
        assert manager.snapshot()['quota']['date'] == '2026-11-16'
        assert manager.snapshot()['quota']['count'] == 0
        with pytest.raises(PapError) as caught:
            manager.try_admit()
        assert caught.value.code == 'DAILY_LIMIT'
        await manager.cancel(admission)
        assert await manager.close()
    asyncio.run(scenario())


@pytest.mark.parametrize('changes', [
    {'dailyRecords': {'date': '2026-02-30', 'count': 1}},
    {'dailyRecords': {'date': '2026-11-15', 'count': True}},
    {'lastCompletedTime': -1},
    {'version': 2},
    {'eta': {'cepat:sdcpp': ['bad sample']}},
    {'jobs': [{'id': '../escape', 'state': 'submitting', 'started': True}]},
])
def test_semantically_corrupt_signed_state_is_preserved_and_refused(tmp_path, changes):
    seed(tmp_path, valid_state(**changes))
    before = {path.name: path.read_bytes() for path in (tmp_path / 'pap').glob('*.json')}
    async def scenario():
        manager = JobManager(tmp_path, config(), lambda: Resolver())
        with pytest.raises(PapError) as caught:
            await manager.open()
        assert caught.value.code == 'STORAGE' and manager.halted
        assert await manager.close()
    asyncio.run(scenario())
    after = {path.name: path.read_bytes() for path in (tmp_path / 'pap').glob('*.json')}
    assert after == before


def test_corrupt_unsigned_native_file_is_not_reset_or_overwritten(tmp_path):
    root = tmp_path / 'pap'
    root.mkdir()
    corrupt = root / ('state-000000000001-' + 'a' * 32 + '.json')
    corrupt.write_bytes(b'{corrupt quota file')
    async def scenario():
        manager = JobManager(tmp_path, config(), lambda: Resolver())
        with pytest.raises(PapError) as caught:
            await manager.open()
        assert caught.value.code == 'STORAGE'
        assert await manager.close()
    asyncio.run(scenario())
    assert corrupt.read_bytes() == b'{corrupt quota file'
    assert list(root.glob('*.json')) == [corrupt]


def test_stalled_actual_file_write_retains_thread_and_does_not_submit_or_close_lease(tmp_path):
    class SlowStorage:
        retained_owners = ()
        def __init__(self):
            self.entered = threading.Event()
            self.resume = threading.Event()
            self.closed = False
            self.saved = []

        def load_state(self):
            return None

        def save_state(self, state):
            if state['dailyRecords']['count']:
                self.entered.set()
                self.resume.wait(3)
            self.saved.append(deepcopy(state))

        def close(self):
            self.closed = True
            return True

    async def scenario():
        storage, resolver = SlowStorage(), Resolver()
        manager = JobManager(tmp_path, config(storage_timeout_s=0.02), lambda: resolver,
                             storage=storage, publisher=publish)
        await manager.open()
        identity = await manager.submit_job(PLAN)
        await finish(manager, identity)
        assert storage.entered.is_set() and not resolver.calls
        assert manager.halted and manager.retained_owners
        assert not await manager.close() and not storage.closed
        storage.resume.set()
        tasks = list(manager._io_tasks)
        await asyncio.gather(*tasks, return_exceptions=True)
        assert await manager.retry_cleanup()
        assert storage.closed and not resolver.calls
        assert any(state['dailyRecords']['count'] == 1 for state in storage.saved)
    asyncio.run(scenario())


def test_one_native_writer_lease_refuses_a_concurrent_manager(tmp_path):
    async def scenario():
        first = JobManager(tmp_path, config(), lambda: Resolver())
        await first.open()
        second = JobManager(tmp_path, config(), lambda: Resolver())
        with pytest.raises(PapError):
            await second.open()
        assert await second.close()
        assert await first.close()
    asyncio.run(scenario())


def test_uncertain_accepted_failure_never_fails_over_or_refunds(tmp_path):
    async def scenario():
        resolver = Resolver(PapError('UNCERTAIN'))
        manager = JobManager(tmp_path, config(), lambda: resolver, publisher=publish)
        await manager.open()
        identity = await manager.submit_job(PLAN)
        await finish(manager, identity)
        assert resolver.calls == 1 and manager.snapshot()['quota']['count'] == 1
        assert manager.halted and manager.snapshot()['jobs'][0]['state'] == 'uncertain'
        assert not await manager.close()
        contents = json.loads(next(Path(tmp_path / 'pap').glob('state-000000000004-*.json')).read_text())
        assert contents['dailyRecords']['count'] == 1
    asyncio.run(scenario())


class RetainedHandle:
    def __init__(self):
        self.allow_close = False
        self.closed = False
        self.calls = 0

    def close(self):
        self.calls += 1
        self.closed = self.allow_close
        return self.closed


@pytest.mark.parametrize('phase', ['load', 'save', 'close'])
def test_io_error_owner_survives_mapping_and_storage_close_success(tmp_path, phase):
    class FailedStorage:
        retained_owners = ()
        def __init__(self, owner):
            self.owner = owner
            self.failed_close = False

        def load_state(self):
            if phase == 'load':
                raise PapError('STORAGE', owners=(self.owner,))
            return None

        def save_state(self, state):
            if phase == 'save':
                raise PapError('STORAGE', owners=(self.owner,))

        def close(self):
            if phase == 'close' and not self.failed_close:
                self.failed_close = True
                raise PapError('CLEANUP', owners=(self.owner,))
            return True  # Closing the main storage lease does not close this other handle.

    async def scenario():
        handle = RetainedHandle()
        manager = JobManager(tmp_path, config(), lambda: Resolver(),
                             storage=FailedStorage(handle), publisher=publish)
        if phase == 'load':
            with pytest.raises(PapError) as caught:
                await manager.open()
            assert caught.value.code == 'STORAGE'
        else:
            await manager.open()
            if phase == 'save':
                identity = await manager.submit_job(PLAN)
                await finish(manager, identity)
        assert not await manager.close()
        assert manager.retained_owners and not handle.closed
        handle.allow_close = True
        assert await manager.close()
        assert handle.closed and not manager.retained_owners
    asyncio.run(scenario())


def test_late_file_error_adopts_owner_after_timed_out_waiter_stops(tmp_path):
    class LateStorage:
        retained_owners = ()
        def __init__(self, owner):
            self.owner = owner
            self.entered, self.finish = threading.Event(), threading.Event()

        def load_state(self):
            return None

        def save_state(self, state):
            self.entered.set()
            self.finish.wait(3)
            raise PapError('STORAGE', owners=(self.owner,))

        def close(self):
            return True

    async def scenario():
        handle = RetainedHandle()
        storage = LateStorage(handle)
        settings = config(storage_timeout_s=0.5)
        manager = JobManager(tmp_path, settings, lambda: Resolver(),
                             storage=storage, publisher=publish)
        await manager.open()
        settings['storage_timeout_s'] = 0.015
        identity = await manager.submit_job(PLAN)
        await finish(manager, identity)
        assert await asyncio.wait_for(asyncio.to_thread(storage.entered.wait, 1), 2)
        assert not await manager.close()
        actual_tasks = tuple(manager._io_tasks)
        storage.finish.set()
        await asyncio.gather(*actual_tasks, return_exceptions=True)
        assert not await manager.retry_cleanup()
        assert manager.retained_owners and not handle.closed
        handle.allow_close = True
        assert await manager.retry_cleanup()
        assert handle.closed and not manager.retained_owners
    asyncio.run(scenario())


def test_storage_owned_handle_has_one_successful_close_proof(tmp_path):
    class Handle(RetainedHandle):
        def close(self):
            assert not self.closed, 'The successfully closed native handle was retried.'
            return super().close()
    class OwningStorage:
        def __init__(self, owner):
            self.owner = owner
            self.retained_owners = []

        def load_state(self):
            return None

        def save_state(self, state):
            self.retained_owners.append(self.owner)
            raise PapError('STORAGE', owners=(self.owner,))

        def close(self):
            self.retained_owners = [owner for owner in self.retained_owners if not owner.close()]
            return not self.retained_owners
    async def scenario():
        handle = Handle()
        manager = JobManager(tmp_path, config(), lambda: Resolver(),
                             storage=OwningStorage(handle), publisher=publish)
        await manager.open()
        identity = await manager.submit_job(PLAN)
        await finish(manager, identity)
        assert not await manager.close() and not handle.closed
        assert handle.calls == 1
        handle.allow_close = True
        assert await manager.close()
        assert handle.calls == 2 and handle.closed and not manager.retained_owners
    asyncio.run(scenario())


def test_nested_file_owner_cleanup_failure_retains_its_new_handle(tmp_path):
    class RootOwner:
        def __init__(self, handle):
            self.handle = handle
            self.calls = 0

        async def aclose(self):
            self.calls += 1
            if self.calls == 1:
                raise PapError('CLEANUP', owners=(self.handle,))
            return True
    class FailedStorage:
        retained_owners = ()
        def __init__(self, owner):
            self.owner = owner

        def load_state(self):
            return None

        def save_state(self, state):
            raise PapError('STORAGE', owners=(self.owner,))

        def close(self):
            return True
    async def scenario():
        handle = RetainedHandle()
        manager = JobManager(tmp_path, config(), lambda: Resolver(),
                             storage=FailedStorage(RootOwner(handle)), publisher=publish)
        await manager.open()
        identity = await manager.submit_job(PLAN)
        await finish(manager, identity)
        assert not await manager.close()
        assert not await manager.retry_cleanup()
        assert not handle.closed and manager.retained_owners
        handle.allow_close = True
        assert await manager.retry_cleanup()
        assert handle.closed and not manager.retained_owners
    asyncio.run(scenario())


def test_real_manager_restart_retains_ready_token_and_authenticated_image_access(tmp_path):
    data = _native_fixture_image()
    class ImageResolver(Resolver):
        async def generate(self, params, on_progress=None, cancel_event=None):
            self.calls += 1
            return ImageResult(data, seed=42, timings={'generateMs': 250})
    async def scenario():
        resolver = ImageResolver()
        outputs = OutputStore(tmp_path)
        async def native_publish(result, identity):
            return await asyncio.to_thread(outputs.publish, result, identity)
        # This checks durable metadata and native close proof, not subsecond scheduling.
        manager = JobManager(tmp_path, config(cleanup_timeout_s=2), lambda: resolver,
                             publisher=native_publish)
        await manager.open()
        identity = await manager.submit_job(ScenePlan(PLAN.params, 'Persisted visible caption', 'senang'))
        await finish(manager, identity)
        ready = manager.snapshot()['jobs'][0]
        assert ready['output']['seed'] == 42
        assert await manager.close()
        unmentioned = await asyncio.to_thread(outputs.publish, ImageResult(data))
        restarted = JobManager(tmp_path, config(cleanup_timeout_s=2), lambda: resolver)
        await restarted.open()
        restored = restarted.snapshot()['jobs']
        assert len(restored) == 1 and restored[0]['id'] == identity
        assert restored[0]['output'] == ready['output']
        assert restored[0]['caption'] == 'Persisted visible caption' and restored[0]['emotion'] == 'senang'
        assert restored[0]['output']['token'] != unmentioned.token
        assert resolver.calls == 1
        assert await asyncio.to_thread(outputs.read, restored[0]['output']['token']) == data
        # An otherwise valid image at an unowned opaque name remains refused.
        forged_token = 'c' * 32 + '.png'
        forged = tmp_path / 'pap' / 'outputs' / forged_token
        forged.write_bytes(data)
        with pytest.raises(PapError) as caught:
            await asyncio.to_thread(outputs.read, forged_token)
        assert caught.value.code == 'STORAGE' and forged.read_bytes() == data
        assert await restarted.close()
    asyncio.run(scenario())


def _native_fixture_image():
    from PySide6.QtCore import QByteArray, QBuffer, QIODevice
    from PySide6.QtGui import QColor, QImage
    image = QImage(8, 6, QImage.Format.Format_ARGB32)
    image.fill(QColor('purple'))
    encoded = QByteArray()
    buffer = QBuffer(encoded)
    assert buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    assert image.save(buffer, 'PNG')
    buffer.close()
    return bytes(encoded)


def _completion_clock():
    return datetime(2026, 11, 15, 12).timestamp()


def _exit_after_ready_before_provider_release(root):
    async def scenario():
        releasing = asyncio.Event()
        data = _native_fixture_image()

        class HeldReleaseResolver(Resolver):
            async def generate(self, params, on_progress=None, cancel_event=None):
                return ImageResult(data, seed=42, timings={'generateMs': 250})

            async def release(self):
                releasing.set()
                await asyncio.Future()

        outputs = OutputStore(root)

        async def native_publish(result, identity):
            return await asyncio.to_thread(outputs.publish, result, identity)

        events = []
        manager = JobManager(root, config(cleanup_timeout_s=2), HeldReleaseResolver,
                             publisher=native_publish, on_event=events.append, clock=_completion_clock)
        await manager.open()
        await manager.submit_job(ScenePlan(PLAN.params, 'Durable caption', 'senang'))
        await asyncio.wait_for(releasing.wait(), timeout=5)
        ready = [event['job'] for event in events if event['job']['state'] == 'ready']
        assert len(ready) == 1
        print(json.dumps({'job': ready[0], 'image_sha256': sha256(data).hexdigest()}), flush=True)
        os._exit(77)

    asyncio.run(scenario())


def test_native_ready_event_is_durable_before_provider_release(tmp_path):
    fixture = Path(__file__).resolve()
    child = subprocess.run([sys.executable, '-B', '-c',
        'import runpy, sys; fixture = runpy.run_path(sys.argv[1]); '
        'fixture["_exit_after_ready_before_provider_release"](sys.argv[2])',
        str(fixture), str(tmp_path)], capture_output=True, timeout=15)
    assert child.returncode == 77, child.stderr
    evidence = json.loads(child.stdout)
    ready = evidence['job']

    def no_provider():
        pytest.fail('Reading a completed image must not prepare a provider.')

    async def scenario():
        reopened = JobManager(tmp_path, config(cooldownMs=60000, cleanup_timeout_s=2),
                              no_provider, clock=_completion_clock)
        await reopened.open()
        try:
            snapshot = reopened.snapshot()
            restored, = snapshot['jobs']
            assert restored['id'] == ready['id'] and restored['state'] == 'ready'
            assert restored['output'] == ready['output'] and restored['output']['seed'] == 42
            assert restored['caption'] == 'Durable caption' and restored['emotion'] == 'senang'
            assert snapshot['quota']['count'] == 1
            assert snapshot['cooldownSeconds'] == 60
            assert reopened._eta.estimate('cepat', 'sdcpp') == 0.25
            assert not reopened.halted
            output = await asyncio.to_thread(OutputStore(tmp_path).read, restored['output']['token'])
            assert sha256(output).hexdigest() == evidence['image_sha256']
        finally:
            assert await reopened.close()

    asyncio.run(scenario())


def test_cancel_and_shutdown_cannot_override_a_ready_commit_in_storage(tmp_path):
    class HeldReadyStore(PapStorage):
        def __init__(self, paths):
            super().__init__(paths)
            self.writing_ready = threading.Event()
            self.finish = threading.Event()

        def save_state(self, state):
            if any(job['state'] == 'ready' for job in state['jobs']):
                self.writing_ready.set()
                assert self.finish.wait(5)
            return super().save_state(state)

    async def scenario():
        storage = HeldReadyStore(tmp_path)
        events = []
        manager = JobManager(tmp_path, config(cleanup_timeout_s=2), Resolver,
                             publisher=publish, storage=storage, on_event=events.append)
        await manager.open()
        identity = await manager.submit_job(PLAN)
        try:
            assert await asyncio.to_thread(storage.writing_ready.wait, 2)
            assert manager.snapshot()['jobs'][0]['state'] == 'publishing'
            assert not await manager.cancel(identity)
            assert not await manager.cancel_all()
            shutdown = asyncio.create_task(manager.close())
            await asyncio.sleep(0)
            assert not shutdown.done()
        finally:
            storage.finish.set()
        assert await shutdown
        assert any(event['job']['state'] == 'ready' for event in events)

    asyncio.run(scenario())


@pytest.mark.parametrize('changes', [
    {'token': '../escape.png'}, {'token': 'C:/private/image.png'},
    {'token': 'a' * 32 + '.svg'}, {'token': 'A' * 32 + '.png'},
    {'width': 0}, {'width': 4097}, {'height': True}, {'height': 1.5},
    {'seed': -1}, {'seed': True}, {'seed': 2**64},
    {'path': 'C:/private/image.png'},
])
def test_signed_malformed_ready_output_metadata_is_preserved_and_refused(tmp_path, changes):
    output = {'token': 'a' * 32 + '.png', 'width': 8, 'height': 6, 'seed': None, **changes}
    job = {'id': 'ready_job', 'state': 'ready', 'started': True, 'provider': 'sdcpp',
           'error': None, 'output': output, 'caption': 'Caption', 'emotion': 'netral'}
    seed(tmp_path, valid_state(jobs=[job]))
    before = {path.name: path.read_bytes() for path in (tmp_path / 'pap').glob('*.json')}
    async def scenario():
        manager = JobManager(tmp_path, config(cleanup_timeout_s=2), lambda: Resolver())
        with pytest.raises(PapError) as caught:
            await manager.open()
        assert caught.value.code == 'STORAGE' and manager.halted
        await assert_native_closed(manager)
    asyncio.run(scenario())
    assert {path.name: path.read_bytes() for path in (tmp_path / 'pap').glob('*.json')} == before


@pytest.mark.parametrize('changes', [
    {'output': None}, {'output': []}, {'output': {'token': 'a' * 32 + '.png'}},
    {'started': False}, {'state': 'cancelled'},
    {'caption': 'a' * 251}, {'caption': 'invalid\0caption'}, {'caption': 'invalid\x01caption'},
    {'caption': 42}, {'emotion': 'C:/private'}, {'emotion': 'a' * 33},
])
def test_signed_inconsistent_ready_presentation_is_preserved_and_refused(tmp_path, changes):
    job = {'id': 'ready_job', 'state': 'ready', 'started': True, 'provider': 'sdcpp', 'error': None,
           'output': {'token': 'a' * 32 + '.png', 'width': 8, 'height': 6, 'seed': None},
           'caption': 'Caption', 'emotion': 'netral', **changes}
    seed(tmp_path, valid_state(jobs=[job]))
    before = {path.name: path.read_bytes() for path in (tmp_path / 'pap').glob('*.json')}
    async def scenario():
        manager = JobManager(tmp_path, config(cleanup_timeout_s=2), lambda: Resolver())
        with pytest.raises(PapError) as caught:
            await manager.open()
        assert caught.value.code == 'STORAGE'
        assert await manager.close()
    asyncio.run(scenario())
    assert {path.name: path.read_bytes() for path in (tmp_path / 'pap').glob('*.json')} == before
