"""Deterministic PAP reservations, cancellation fences and owned cleanup."""

import asyncio
from copy import deepcopy
import json
import threading
import warnings

import pytest

from amika.pap.config import PapConfig
from amika.pap.contracts import GenerationParams, ImageOutput, ImageResult, PapError, ScenePlan
from amika.pap.eta_store import EtaStore
from amika.pap.job_manager import Admission, JobManager


PLAN = ScenePlan(GenerationParams('private scene prompt'), 'Private caption')
IMAGE = ImageResult(b'deterministic image fixture', timings={'generateMs': 1000})
OUTPUT = ImageOutput('a' * 32 + '.png', 32, 32, 7)


class FixtureStorage:
    def __init__(self, state=None):
        self.state = deepcopy(state)
        self.writes = []
        self.closed = False
        self.retained_owners = []

    def load_state(self):
        return deepcopy(self.state)

    def save_state(self, state):
        self.state = deepcopy(state)
        self.writes.append(deepcopy(state))

    def close(self):
        self.closed = True
        return True


class Resolver:
    name = 'comfyui'

    def __init__(self):
        self.prepared = asyncio.Event()
        self.generating = asyncio.Event()
        self.generate_gate = asyncio.Event()
        self.release_gate = None
        self.preparation_gate = None
        self.error = None
        self.calls = 0
        self.releases = 0
        self.cancels = 0
        self.progress = None
        self.event = None

    async def prepare(self, cancel_event=None):
        self.prepared.set()
        if self.preparation_gate is not None:
            await cancel_event.wait()
            await self.preparation_gate.wait()
            raise PapError('CANCELLED')
        return True

    async def generate(self, params, on_progress=None, cancel_event=None):
        self.calls += 1
        self.event = cancel_event
        self.progress = on_progress
        self.generating.set()
        waiter = asyncio.create_task(cancel_event.wait())
        complete = asyncio.create_task(self.generate_gate.wait())
        try:
            await asyncio.wait({waiter, complete}, return_when=asyncio.FIRST_COMPLETED)
            if cancel_event.is_set():
                raise PapError('CANCELLED')
            if self.error:
                raise self.error
            return IMAGE
        finally:
            waiter.cancel()
            complete.cancel()
            await asyncio.gather(waiter, complete, return_exceptions=True)

    async def cancel(self):
        self.cancels += 1

    async def release(self):
        self.releases += 1
        if self.release_gate is not None:
            await self.release_gate.wait()


async def publisher(result, job_id):
    assert result is IMAGE
    return OUTPUT


def config(**overrides):
    return {'maxQueue': 1, 'dailyLimit': 10, 'cooldownMs': 0,
            'health_timeout_s': 0.5, 'job_timeout_s': 0.5,
            'cleanup_timeout_s': 0.1, **overrides}


async def harness(tmp_path, *, selected=None, settings=None, **kwargs):
    resolver = selected or Resolver()
    storage = kwargs.pop('storage', FixtureStorage())
    manager = JobManager(tmp_path, settings or config(), lambda: resolver,
                         publisher=publisher, storage=storage, **kwargs)
    await manager.open()
    return manager, resolver, storage


async def settled(manager, identity):
    task = manager._jobs[identity].task
    if task is not None:
        await asyncio.wait_for(asyncio.shield(task), 2)


async def eventually(check):
    async def poll():
        while not check():
            await asyncio.sleep(0.001)
    await asyncio.wait_for(poll(), 2)


def test_admission_is_atomic_has_no_io_and_queue_zero_holds_active(tmp_path):
    async def scenario():
        manager, resolver, storage = await harness(tmp_path, settings=config(maxQueue=0))
        admission = manager.try_admit('private user text', 'turn_1')
        assert isinstance(admission, Admission)
        assert not storage.writes and not resolver.prepared.is_set()
        with pytest.raises(PapError, match='queue is full'):
            manager.try_admit()
        assert await manager.cancel(admission)
        assert manager.snapshot()['quota']['reserved'] == 0
        assert manager.try_admit().id != admission.id
        assert await manager.close()
    asyncio.run(scenario())


def test_concurrent_submission_cannot_overfill_queue_or_daily_reservations(tmp_path):
    async def scenario():
        manager, resolver, _ = await harness(tmp_path, settings=config(dailyLimit=2))
        results = await asyncio.gather(*(manager.submit_job(PLAN) for _ in range(6)), return_exceptions=True)
        ids = [result for result in results if isinstance(result, str)]
        assert len(ids) == 2
        assert all(isinstance(result, (str, PapError)) for result in results)
        await resolver.generating.wait()
        assert manager.snapshot()['quota'] == {'date': manager._date(), 'count': 1, 'reserved': 1, 'limit': 2}
        assert await manager.cancel(ids[1])
        assert manager.snapshot()['quota']['reserved'] == 0
        replacement = await manager.submit_job(PLAN)
        assert replacement not in ids
        assert await manager.close()
    asyncio.run(scenario())


def test_invalid_plan_refunds_only_its_supplied_admission(tmp_path):
    async def scenario():
        manager, _, _ = await harness(tmp_path)
        active, queued = manager.try_admit(), manager.try_admit()
        with pytest.raises(PapError) as caught:
            await manager.submit_job(None, queued)
        assert caught.value.code == 'BAD_REQUEST'
        assert manager.snapshot()['quota']['reserved'] == 1
        forged = Admission(active.id, 'incorrect nonce')
        with pytest.raises(PapError):
            await manager.submit_job(None, forged)
        assert manager.snapshot()['quota']['reserved'] == 1
        assert await manager.close()
    asyncio.run(scenario())


def test_request_returns_before_readiness_and_cancelled_readiness_skips_planning(tmp_path):
    async def scenario():
        resolver = Resolver()
        resolver.preparation_gate = asyncio.Event()
        planned = []
        async def planner(text, cancel_event=None):
            planned.append(text)
            return PLAN
        manager, _, _ = await harness(tmp_path, selected=resolver, planner=planner)
        identity = await manager.request('private text', 'turn_1')
        assert not resolver.prepared.is_set()
        await resolver.prepared.wait()
        assert await manager.cancel(identity)
        await settled(manager, identity)
        assert not planned and not resolver.calls
        assert manager.snapshot()['quota']['count'] == 0
        assert manager.halted and manager.retained_owners
        resolver.preparation_gate.set()
        await eventually(lambda: all(task.done() for task in manager._jobs[identity].tasks))
        assert await manager.retry_cleanup()
        assert not manager.halted and resolver.releases == 1
        assert await manager.close()
    asyncio.run(scenario())


def test_cancelling_held_planner_refunds_but_retains_actual_operation(tmp_path):
    async def scenario():
        entered, released = asyncio.Event(), asyncio.Event()
        async def planner(text, cancel_event=None):
            entered.set()
            await cancel_event.wait()
            await released.wait()
            return PLAN
        manager, resolver, _ = await harness(tmp_path, planner=planner)
        identity = await manager.request('pap fixture')
        await entered.wait()
        await manager.cancel(identity)
        await settled(manager, identity)
        assert manager.halted and manager.snapshot()['quota']['count'] == 0
        assert not resolver.calls
        released.set()
        await eventually(lambda: all(task.done() for task in manager._jobs[identity].tasks))
        assert await manager.retry_cleanup()
        assert await manager.close()
    asyncio.run(scenario())


def test_charge_is_durable_before_generate_and_failure_retains_it(tmp_path):
    async def scenario():
        manager, resolver, storage = await harness(tmp_path)
        identity = await manager.submit_job(PLAN)
        await resolver.generating.wait()
        assert storage.state['dailyRecords']['count'] == 1
        assert next(job for job in storage.state['jobs'] if job['id'] == identity)['state'] == 'submitting'
        resolver.error = RuntimeError('secret C:/path workflow prompt bearer token')
        resolver.generate_gate.set()
        await settled(manager, identity)
        status = manager.snapshot()
        assert status['quota']['count'] == 1 and status['jobs'][0]['error'] == 'FAILED'
        assert not storage.state['eta']
        assert 'secret' not in json.dumps(status) and 'private' not in json.dumps(status)
        assert await manager.close()
    asyncio.run(scenario())


def test_running_cancel_keeps_charge_and_fences_late_progress(tmp_path):
    async def scenario():
        manager, resolver, storage = await harness(tmp_path)
        identity = await manager.submit_job(PLAN)
        await resolver.generating.wait()
        resolver.progress({'value': 5, 'max': 10, 'secret': 'private'})
        assert manager.snapshot()['jobs'][0]['progress']['percentage'] == 50
        await manager.cancel(identity)
        resolver.progress({'value': 10, 'max': 10})
        await settled(manager, identity)
        assert manager.snapshot()['jobs'][0]['state'] == 'cancelled'
        assert manager.snapshot()['jobs'][0]['output'] is None
        assert 'caption' not in manager.snapshot()['jobs'][0]
        assert 'emotion' not in manager.snapshot()['jobs'][0]
        assert storage.state['dailyRecords']['count'] == 1 and not storage.state['eta']
        assert resolver.cancels == 1 and resolver.releases == 1
        assert await manager.close()
    asyncio.run(scenario())


def test_cancel_ready_race_during_publication_never_publishes_token(tmp_path):
    async def scenario():
        entered, released = asyncio.Event(), asyncio.Event()
        async def held_publisher(result, job_id):
            entered.set()
            await released.wait()
            return OUTPUT
        resolver = Resolver()
        manager = JobManager(tmp_path, config(), lambda: resolver,
                             publisher=held_publisher, storage=FixtureStorage())
        await manager.open()
        identity = await manager.submit_job(PLAN)
        await resolver.generating.wait()
        resolver.generate_gate.set()
        await entered.wait()
        await manager.cancel(identity)
        released.set()
        await settled(manager, identity)
        assert manager.snapshot()['jobs'][0]['state'] == 'cancelled'
        assert manager.snapshot()['jobs'][0]['output'] is None
        assert not manager._eta.samples
        assert await manager.close()
    asyncio.run(scenario())


def test_total_deadline_rejects_late_result_and_retains_owner_until_join(tmp_path):
    async def scenario():
        class LateResolver(Resolver):
            async def generate(self, params, on_progress=None, cancel_event=None):
                self.calls += 1
                self.generating.set()
                await self.generate_gate.wait()
                return IMAGE
        resolver = LateResolver()
        manager, _, storage = await harness(tmp_path, selected=resolver,
                                           settings=config(job_timeout_s=0.015))
        identity = await manager.submit_job(PLAN)
        await settled(manager, identity)
        assert manager.halted and storage.state['dailyRecords']['count'] == 1
        assert manager.snapshot()['jobs'][0]['output'] is None
        assert not await manager.close()
        resolver.generate_gate.set()
        await eventually(lambda: all(task.done() for task in manager._jobs[identity].tasks))
        assert await manager.retry_cleanup()
        assert manager.snapshot()['jobs'][0]['output'] is None
    asyncio.run(scenario())


def test_next_job_waits_for_actual_successful_release(tmp_path):
    async def scenario():
        first, second = Resolver(), Resolver()
        first.release_gate = asyncio.Event()
        selected = iter((first, second))
        manager = JobManager(tmp_path, config(cleanup_timeout_s=0.2), lambda: next(selected),
                             publisher=publisher, storage=FixtureStorage())
        await manager.open()
        one, two = await manager.submit_job(PLAN), await manager.submit_job(PLAN)
        await first.generating.wait()
        first.generate_gate.set()
        await eventually(lambda: first.releases == 1)
        assert not second.prepared.is_set()
        assert manager.snapshot()['jobs'][0]['state'] == 'ready'
        assert not await manager.cancel(one)
        first.release_gate.set()
        await settled(manager, one)
        await second.generating.wait()
        second.generate_gate.set()
        await settled(manager, two)
        assert await manager.close()
    asyncio.run(scenario())


def test_reduced_daily_limit_is_rechecked_for_queued_job(tmp_path):
    async def scenario():
        settings = config()
        manager, resolver, _ = await harness(tmp_path, settings=settings)
        first, second = await manager.submit_job(PLAN), await manager.submit_job(PLAN)
        await resolver.generating.wait()
        settings['dailyLimit'] = 1
        resolver.generate_gate.set()
        await settled(manager, first)
        await eventually(lambda: manager._jobs[second].task is not None)
        await settled(manager, second)
        assert resolver.calls == 1
        assert manager._jobs[second].error == 'DAILY_LIMIT'
        assert manager.snapshot()['quota']['reserved'] == 0
        assert await manager.close()
    asyncio.run(scenario())


def test_queued_job_waits_for_completion_cooldown_and_can_cancel(tmp_path):
    async def scenario():
        manager, resolver, _ = await harness(tmp_path, settings=config(cooldownMs=1000))
        first, second = await manager.submit_job(PLAN), await manager.submit_job(PLAN)
        await resolver.generating.wait()
        resolver.generate_gate.set()
        await settled(manager, first)
        await eventually(lambda: manager._jobs[second].state == 'cooldown')
        assert resolver.calls == 1
        await manager.cancel(second)
        await settled(manager, second)
        assert manager.snapshot()['quota']['count'] == 1
        assert manager.snapshot()['quota']['reserved'] == 0
        assert await manager.close()
    asyncio.run(scenario())


def test_pap_config_total_timeout_property_is_used(tmp_path):
    async def scenario():
        manager, resolver, _ = await harness(tmp_path, settings=PapConfig(
            cooldown_ms=0, job_timeout_ms=10, cleanup_timeout_ms=100))
        identity = await manager.submit_job(PLAN)
        await settled(manager, identity)
        assert manager._jobs[identity].error == 'TIMEOUT'
        assert resolver.event.is_set()
        assert await manager.close()
    asyncio.run(scenario())


def test_eta_is_bounded_per_provider_and_unknown_is_null():
    eta = EtaStore(history_size=2)
    assert eta.estimate('cepat', 'comfyui') is None
    for seconds in (1, 2, 3):
        eta.record_success('cepat', 'comfyui', seconds * 1000)
    assert eta.estimate('cepat', 'comfyui') == 2.5
    assert eta.estimate('cepat', 'sdcpp') is None
    assert eta.public() == {'cepat:comfyui': [2000.0, 3000.0]}


def test_submission_ack_is_durable_and_private_before_history_polling(tmp_path):
    async def scenario():
        storage = FixtureStorage()
        class AcknowledgedResolver(Resolver):
            def set_submission_callback(self, callback):
                self.submitted_callback = callback

            async def generate(self, params, on_progress=None, cancel_event=None):
                await self.submitted_callback('provider_prompt_1')
                saved = next(job for job in storage.state['jobs'] if job['started'])
                assert saved['submission'] == {'promptId': 'provider_prompt_1'}
                assert storage.state['dailyRecords']['count'] == 1
                return IMAGE
        manager, _, _ = await harness(tmp_path, selected=AcknowledgedResolver(), storage=storage)
        identity = await manager.submit_job(PLAN)
        await settled(manager, identity)
        assert manager.snapshot()['jobs'][0]['state'] == 'ready'
        assert 'provider_prompt_1' not in json.dumps(manager.snapshot())
        assert await manager.close()
    asyncio.run(scenario())


def test_actual_resolver_local_readiness_fallback_reports_selected_provider(tmp_path):
    from amika.pap.provider_resolver import ProviderResolver
    async def scenario():
        class Offline(Resolver):
            async def prepare(self, cancel_event=None):
                await asyncio.sleep(0.03)
                raise PapError('UNAVAILABLE')
        fallback = Resolver()
        fallback.generate_gate.set()
        settings = PapConfig(provider='auto', auto_order=('comfyui', 'sdcpp'), cooldown_ms=0,
                             health_timeout_ms=40, cleanup_timeout_ms=100)
        selected = ProviderResolver(settings, factories={
            'comfyui': lambda config: Offline(), 'sdcpp': lambda config: fallback})
        manager, _, _ = await harness(tmp_path, selected=selected, settings=settings)
        identity = await manager.submit_job(PLAN)
        await settled(manager, identity)
        assert manager.snapshot()['jobs'][0]['state'] == 'ready'
        assert manager.snapshot()['jobs'][0]['provider'] == 'sdcpp'
        assert fallback.calls == 1 and manager.snapshot()['quota']['count'] == 1
        assert await manager.close()
    asyncio.run(scenario())


@pytest.mark.parametrize('phase', ['cancel', 'release', 'owner_close'])
def test_cleanup_error_owners_survive_retry_task_replacement(tmp_path, phase):
    async def scenario():
        class Handle:
            def __init__(self):
                self.closed = False
                self.allow_close = False
                self.calls = 0

            def close(self):
                self.calls += 1
                self.closed = self.allow_close
                return self.closed
        handle = Handle()
        class RootOwner:
            def __init__(self):
                self.calls = 0

            async def aclose(self):
                self.calls += 1
                if self.calls == 1:
                    raise PapError('CLEANUP', owners=(handle,))
                return True
        root_owner = RootOwner()
        class FailedResolver(Resolver):
            async def cancel(self):
                self.cancels += 1
                if phase == 'cancel' and self.cancels == 1:
                    raise PapError('CLEANUP', owners=(handle,))

            async def release(self):
                self.releases += 1
                if phase == 'release' and self.releases == 1:
                    raise PapError('CLEANUP', owners=(handle,))
        selected = FailedResolver()
        if phase == 'owner_close':
            selected.error = PapError('FAILED', owners=(root_owner,))
        selected.generate_gate.set()
        manager, _, _ = await harness(tmp_path, selected=selected)
        identity = await manager.submit_job(PLAN)
        if phase == 'cancel':
            await selected.generating.wait()
            await manager.cancel(identity)
        await settled(manager, identity)
        assert manager.halted and manager.retained_owners
        assert not await manager.retry_cleanup()
        assert not handle.closed and manager.retained_owners
        assert not await manager.close()
        handle.allow_close = True
        assert await manager.retry_cleanup()
        assert handle.closed and handle.calls > 0
        assert not manager.retained_owners
    asyncio.run(scenario())


def test_cancel_all_fences_active_queued_and_unsubmitted_before_first_write(tmp_path):
    async def scenario():
        resolver = Resolver()
        resolver.release_gate = asyncio.Event()
        storage = FixtureStorage()
        manager, _, _ = await harness(tmp_path, selected=resolver, settings=config(maxQueue=2),
                                      storage=storage)
        active = await manager.submit_job(PLAN)
        await resolver.generating.wait()
        queued = await manager.submit_job(PLAN)
        pending = manager.try_admit('held private planning input')
        original_save = storage.save_state
        def checked_save(state):
            assert all(manager._jobs[identity].cancel_event.is_set()
                       for identity in (active, queued, pending.id))
            assert manager._bulk_cancelling or manager._jobs[queued].state == 'cancelled'
            original_save(state)
        storage.save_state = checked_save
        assert await manager.cancel_all()
        assert manager.snapshot()['quota']['count'] == 1
        assert manager.snapshot()['quota']['reserved'] == 0
        assert manager._jobs[queued].state == manager._jobs[pending.id].state == 'cancelled'
        assert resolver.calls == 1 and manager._jobs[queued].task is None
        resolver.release_gate.set()
        await settled(manager, active)
        assert resolver.calls == 1
        assert not await manager.cancel_all()
        assert await manager.close()
    asyncio.run(scenario())


def test_ready_presentation_is_bounded_and_absent_from_pending_status(tmp_path):
    async def scenario():
        manager, resolver, storage = await harness(tmp_path)
        plan = ScenePlan(GenerationParams('private prompt'), 'Visible photo caption' * 30, 'senang')
        identity = await manager.submit_job(plan)
        await resolver.generating.wait()
        pending = manager.snapshot()['jobs'][0]
        assert 'caption' not in pending and 'emotion' not in pending
        resolver.generate_gate.set()
        await settled(manager, identity)
        ready = manager.snapshot()['jobs'][0]
        assert ready['caption'] == plan.caption and len(ready['caption']) == 250
        assert ready['emotion'] == 'senang'
        saved = next(job for job in storage.state['jobs'] if job['id'] == identity)
        assert saved['caption'] == ready['caption'] and saved['emotion'] == 'senang'
        assert await manager.close()
    asyncio.run(scenario())


def test_cancellation_during_initial_persist_closes_unstarted_resolver_coroutine(tmp_path):
    class PreparingStorage(FixtureStorage):
        def __init__(self):
            super().__init__()
            self.entered, self.resume = threading.Event(), threading.Event()

        def save_state(self, state):
            if any(job['state'] == 'preparing' for job in state['jobs']):
                self.entered.set()
                self.resume.wait(2)
            super().save_state(state)
    async def scenario():
        storage = PreparingStorage()
        manager, resolver, _ = await harness(tmp_path, storage=storage)
        identity = await manager.submit_job(PLAN)
        assert await asyncio.wait_for(asyncio.to_thread(storage.entered.wait, 1), 2)
        await manager.cancel(identity)
        storage.resume.set()
        await settled(manager, identity)
        assert not resolver.prepared.is_set() and not resolver.calls
        assert manager.snapshot()['quota']['count'] == 0
        assert await manager.close()
    with warnings.catch_warnings(record=True) as observed:
        warnings.simplefilter('always', RuntimeWarning)
        asyncio.run(scenario())
    assert not [warning for warning in observed if 'never awaited' in str(warning.message)]
