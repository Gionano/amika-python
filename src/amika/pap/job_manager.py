"""Native PAP reservations, durable quota and fenced provider ownership.

All public methods belong to one asyncio worker loop. Admission deliberately
does no I/O and contains no await. Provider, planner and file tasks outlive a
cancelled waiter until their actual completion is observed.
"""

import asyncio
from collections import deque
from dataclasses import dataclass, field, replace
from datetime import date, datetime
import inspect
import math
import re
import time
from uuid import uuid4
from weakref import WeakSet

from .contracts import ImageOutput, ImageResult, PapError, ScenePlan
from .eta_store import EtaStore
from .storage import PapStorage


_TERMINAL = {'ready', 'failed', 'cancelled', 'uncertain'}
_STATES = _TERMINAL | {'reserved', 'queued', 'preparing', 'planning', 'cooldown',
                      'submitting', 'generating', 'publishing'}
_PROVIDERS = {'comfyui', 'comfyui-managed', 'sdcpp', 'cloud', 'cloudflare'}
_IDENTITY = re.compile(r'[A-Za-z0-9_-]{1,100}\Z')
_PROMPT = re.compile(r'[A-Za-z0-9_-]{1,128}\Z')
_SUBMISSION = {'endpoint', 'clientId', 'saveNode', 'prefix', 'seed'}


@dataclass(frozen=True)
class Admission:
    id: str
    _nonce: str = field(repr=False)


@dataclass(eq=False)
class _Job:
    id: str
    turn_id: str = ''
    state: str = 'reserved'
    text: str = field(default='', repr=False)
    plan: ScenePlan | None = field(default=None, repr=False)
    nonce: str = field(default_factory=lambda: uuid4().hex, repr=False)
    reserved: bool = True
    started: bool = False
    submitted: bool = False
    provider: str | None = None
    progress: dict | None = None
    error: str | None = None
    output: dict | None = None
    eta: float | None = None
    preset: str = 'cepat'
    cancel_event: asyncio.Event = field(default_factory=asyncio.Event, repr=False)
    resolver: object = field(default=None, repr=False)
    tasks: set = field(default_factory=set, repr=False)
    task: asyncio.Task | None = field(default=None, repr=False)
    cancel_task: asyncio.Task | None = field(default=None, repr=False)
    release_task: asyncio.Task | None = field(default=None, repr=False)
    release_confirmed: bool = False
    external_owners: list = field(default_factory=list, repr=False)
    recovery: bool = False
    restored_recovery: bool = False
    owner_tasks: dict = field(default_factory=dict, repr=False)
    submission: dict | None = field(default=None, repr=False)
    discard: bool = False
    committing_ready: bool = False
    caption: str = field(default='', repr=False)
    emotion: str = field(default='netral', repr=False)

    def public(self):
        value = {'id': self.id, 'turnId': self.turn_id, 'state': self.state,
                'provider': self.provider, 'progress': dict(self.progress) if self.progress else None,
                'error': self.error, 'output': dict(self.output) if self.output else None,
                'etaSeconds': self.eta}
        if self.state == 'ready' and self.output is not None:
            value.update(caption=self.caption, emotion=self.emotion)
        return value


def _finite(value):
    return type(value) in (int, float) and math.isfinite(value) and value >= 0


def _recoverable(submission, provider=None):
    if not isinstance(submission, dict):
        return False
    patterns = {'prefix': r'Amika_[a-f0-9]{32}'}
    if 'managedRun' in submission:
        from .managed_recovery import valid_managed_identity

        return provider in (None, 'comfyui-managed') and valid_managed_identity(submission)
    if provider not in (None, 'comfyui') or set(submission) - {'promptId'} != _SUBMISSION:
        return False
    patterns.update(endpoint=r'[a-f0-9]{64}', clientId=r'[a-f0-9]{32}',
                    saveNode=r'[A-Za-z0-9_-]{1,128}')
    return (all(type(submission[key]) is str and re.fullmatch(regex, submission[key])
                for key, regex in patterns.items())
            and type(submission['seed']) is int and 0 <= submission['seed'] <= 2**63 - 1)


class JobManager:
    def __init__(self, paths, config, resolver_factory, planner=None, publisher=None,
                 clock=time.time, monotonic=time.monotonic, *, storage=None, on_event=None,
                 recover_output=None):
        self.paths = paths
        self.config = config
        self.resolver_factory = resolver_factory
        self.planner = planner
        self.publisher = publisher
        self.recover_output = recover_output
        self.clock = clock
        self.monotonic = monotonic
        self.storage = storage if storage is not None else PapStorage(paths)
        self.on_event = on_event
        self._loop = None
        self._opened = False
        self._closing = False
        self._bulk_cancelling = False
        self._storage_failed = False
        self._jobs = {}
        self._queue = deque()
        self._active = None
        self._retained = set()
        self._io_tasks = set()
        self._io_owners = []
        self._io_owner_tasks = {}
        self._observed_errors = WeakSet()
        self._write_lock = asyncio.Lock()
        self._cleanup_lock = asyncio.Lock()
        self._recovery_lock = asyncio.Lock()
        self._today = self._date()
        self._daily_count = 0
        self._last_completed = 0.0
        self._eta = EtaStore()
        self._storage_closed = False
        self._storage_close_task = None
        self._storage_close_owners = ()

    def _cfg(self, snake, camel, default):
        current = self.config() if callable(self.config) else self.config
        if isinstance(current, dict):
            return current.get(snake, current.get(camel, default))
        return getattr(current, snake, default)

    def _duration(self, snake, camel, default):
        value = self._cfg(snake, snake, None)
        if value is None:
            milliseconds = self._cfg(snake.removesuffix('_s') + '_ms', camel, None)
            value = milliseconds / 1000 if _finite(milliseconds) else default
        return float(value) if _finite(value) and value > 0 else float(default)

    def _readiness_budget(self):
        selected = self._cfg('provider', 'provider', 'auto')
        order = self._cfg('auto_order', 'autoOrder', ('comfyui', 'comfyui-managed', 'sdcpp'))
        count = len(order) if selected == 'auto' and isinstance(order, (tuple, list)) else 1
        return max(1, min(32, count)) * (
            2 * self._duration('health_timeout_s', 'healthTimeoutMs', 1.5)
            + 3 * self._duration('cleanup_timeout_s', 'cleanupTimeoutMs', 2))

    def _date(self):
        return datetime.fromtimestamp(self.clock()).date().isoformat()

    def _check_loop(self):
        if asyncio.get_running_loop() is not self._loop or not self._opened:
            raise PapError('UNAVAILABLE')

    @property
    def halted(self):
        return (self._storage_failed or bool(self._retained) or bool(self._io_owners)
                or bool(getattr(self.storage, 'retained_owners', ())))

    @property
    def retained_owners(self):
        # Ownership objects intentionally never enter snapshots/events.
        owners = list(self._retained)
        owners.extend(task for task in self._io_tasks if not task.done())
        owners.extend(self._io_owners)
        owners.extend(getattr(self.storage, 'retained_owners', ()))
        unique = []
        for owner in owners:
            if not any(owner is existing for existing in unique):
                unique.append(owner)
        return tuple(unique)

    def _reset_day(self):
        today = self._date()
        if today != self._today:
            self._today = today
            self._daily_count = 0

    def _cooldown_remaining(self):
        milliseconds = self._cfg('cooldown_ms', 'cooldownMs', 0)
        if not _finite(milliseconds):
            raise PapError('BAD_REQUEST')
        return max(0, self._last_completed / 1000 + milliseconds / 1000 - self.clock())

    def _limits(self, *, admission=False):
        self._reset_day()
        if self._closing:
            raise PapError('CANCELLED')
        if admission and self._bulk_cancelling:
            raise PapError('BUSY')
        if self.halted:
            raise PapError('STORAGE' if self._storage_failed else 'CLEANUP')
        if self._cfg('enabled', 'enabled', True) is not True:
            raise PapError('UNAVAILABLE')
        limit = self._cfg('daily_limit', 'dailyLimit', 20)
        maximum = self._cfg('max_queue', 'maxQueue', 1)
        if type(limit) is not int or limit < 0 or type(maximum) is not int or maximum < 0:
            raise PapError('BAD_REQUEST')
        reserved = sum(job.reserved for job in self._jobs.values()) if admission else 0
        if self._daily_count + reserved >= limit:
            raise PapError('DAILY_LIMIT')
        if admission and self._cooldown_remaining() > 0:
            raise PapError('COOLDOWN')
        if admission and self._active is not None and len(self._queue) >= maximum:
            raise PapError('BUSY')

    async def open(self):
        if self._opened:
            self._check_loop()
            return
        self._loop = asyncio.get_running_loop()
        try:
            state = await self._file_call(self.storage.load_state)
            changed = self._load(state)
            self._opened = True
            if changed:
                await self._persist()
        except BaseException as error:
            self._storage_failed = True
            self._adopt_error(self._io_owners, error)
            raise PapError('STORAGE', owners=self._error_owners(error)) from None

    def _load(self, state):
        if state is None:
            return False
        if not isinstance(state, dict):
            raise PapError('STORAGE')
        records = state.get('dailyRecords')
        completed = state.get('lastCompletedTime')
        if (not isinstance(records, dict) or type(records.get('count')) is not int
                or records['count'] < 0 or not _finite(completed)
                or type(records.get('date')) is not str):
            raise PapError('STORAGE')
        try:
            if date.fromisoformat(records['date']).isoformat() != records['date']:
                raise ValueError
        except ValueError:
            raise PapError('STORAGE') from None
        if state.get('version', 1) != 1 or not isinstance(state.get('jobs', []), list):
            raise PapError('STORAGE')
        self._today, self._daily_count = records['date'], records['count']
        self._last_completed = float(completed)
        eta = state.get('eta', {})
        if not isinstance(eta, dict):
            raise PapError('STORAGE')
        self._eta = EtaStore(eta, self._cfg('eta_history_size', 'etaHistorySize', 5))
        changed = False
        for saved in state.get('jobs', []):
            if (not isinstance(saved, dict) or type(saved.get('id')) is not str
                    or not _IDENTITY.fullmatch(saved['id']) or saved['id'] in self._jobs
                    or saved.get('state') not in _STATES or type(saved.get('started')) is not bool
                    or type(saved.get('turnId', '')) is not str
                    or saved.get('turnId') and not _IDENTITY.fullmatch(saved['turnId'])
                    or saved.get('provider') not in _PROVIDERS | {None}
                    or saved.get('error') is not None and saved['error'] not in
                    ('CANCELLED', 'FAILED', 'TIMEOUT', 'UNCERTAIN', 'CLEANUP', 'STORAGE',
                     'BAD_REQUEST', 'UNAVAILABLE', 'AUTH', 'RATE_LIMIT', 'MAPPING', 'BLOCKED',
                     'DAILY_LIMIT', 'COOLDOWN', 'BUSY')):
                raise PapError('STORAGE')
            job = _Job(saved['id'], turn_id=saved.get('turnId', ''), state=saved['state'],
                       started=saved['started'], reserved=False, provider=saved.get('provider'),
                       error=saved.get('error'))
            if 'caption' in saved or 'emotion' in saved:
                caption, emotion = saved.get('caption', ''), saved.get('emotion', 'netral')
                if (job.state != 'ready' or type(caption) is not str or len(caption) > 250
                        or any((ord(char) < 32 and char not in '\n\t')
                               or 0xd800 <= ord(char) <= 0xdfff for char in caption)
                        or type(emotion) is not str or not re.fullmatch(r'[a-z_]{1,32}', emotion)):
                    raise PapError('STORAGE')
                job.caption, job.emotion = caption, emotion
            output = saved.get('output')
            if job.state == 'ready':
                if (not job.started or not isinstance(output, dict)
                        or set(output) != {'token', 'width', 'height', 'seed'}):
                    raise PapError('STORAGE')
                try:
                    job.output = ImageOutput(**output).public()
                except (PapError, TypeError, ValueError):
                    raise PapError('STORAGE') from None
            elif output is not None:
                raise PapError('STORAGE')
            submission = saved.get('submission')
            if submission is not None:
                if (not isinstance(submission, dict) or not job.started
                        or ('promptId' in submission and (type(submission['promptId']) is not str
                            or not _PROMPT.fullmatch(submission['promptId'])))
                        or set(submission) != {'promptId'} and
                        (job.provider not in ('comfyui', 'comfyui-managed')
                         or not _recoverable(submission, job.provider))):
                    raise PapError('STORAGE')
                job.submission = dict(submission)
            if 'discard' in saved:
                if saved['discard'] is not True or not _recoverable(job.submission):
                    raise PapError('STORAGE')
                job.discard = True
            # Only persisted opaque metadata is restored. Reading image bytes
            # remains a separate authenticated OutputStore operation; no discovery.
            if job.state not in _TERMINAL:
                job.state = 'uncertain' if job.started else 'cancelled'
                job.error = 'UNCERTAIN' if job.started else 'CANCELLED'
                changed = True
            if job.state == 'uncertain':
                job.recovery = True
                job.restored_recovery = True
                self._retained.add(job)
            self._jobs[job.id] = job
        self._reset_day()
        return changed or self._today != records['date']

    async def _file_call(self, function, *args):
        task = asyncio.create_task(asyncio.to_thread(function, *args))
        self._io_tasks.add(task)
        task.add_done_callback(self._observe_io)
        done, _ = await asyncio.wait({task}, timeout=self._duration(
            'storage_timeout_s', 'storageTimeoutMs', 5))
        if not done:
            raise PapError('STORAGE')
        return task.result()

    def _observe_io(self, task):
        if task not in self._observed_errors and not task.cancelled():
            self._observed_errors.add(task)
            error = task.exception()
            if error is not None:
                self._storage_failed = True
                # The actual file task may fail after its waiter already stopped.
                # Transfer its native owners before the task reference is dropped.
                self._adopt_error(self._io_owners, error)
        self._io_tasks.discard(task)

    @staticmethod
    def _error_owners(error):
        if error is None:
            return ()
        owners = getattr(error, 'owners', ()) or getattr(error, 'retained_owners', ())
        return tuple(owners)

    def _adopt_error(self, target, error, *, exclude=()):
        for owner in self._error_owners(error):
            if (not any(owner is existing for existing in target)
                    and not any(owner is existing for existing in exclude)):
                target.append(owner)

    def _state(self, replacement=None, completed=None, eta=None):
        jobs = []
        for job in self._visible_jobs():
            if replacement is not None and job.id == replacement.id:
                job = replacement
            saved = job.public()
            saved.pop('progress')
            saved.pop('etaSeconds')
            saved['started'] = job.started
            if job.submission is not None:
                saved['submission'] = dict(job.submission)
            if job.discard and _recoverable(job.submission):
                saved['discard'] = True
            jobs.append(saved)
        return {'version': 1, 'dailyRecords': {'date': self._today, 'count': self._daily_count},
                'lastCompletedTime': self._last_completed if completed is None else completed,
                'jobs': jobs, 'eta': (self._eta if eta is None else eta).public()}

    async def _persist(self, replacement=None, completed=None):
        async with self._write_lock:
            await self._save_state(self._state(replacement, completed))

    async def _save_state(self, state):
        # A timed-out native write may still own the storage lease. Never
        # launch a competing write behind it or reset its quota intention.
        if self._storage_failed or self._storage_closed:
            raise PapError('STORAGE')
        try:
            await self._file_call(self.storage.save_state, state)
        except BaseException as error:
            self._storage_failed = True
            self._adopt_error(self._io_owners, error)
            raise PapError('STORAGE', owners=self._error_owners(error)) from None

    async def _commit_ready(self, job, ready, duration):
        async with self._write_lock:
            self._fence(job)
            completed = self.clock() * 1000
            eta = EtaStore(self._eta.public(), self._eta.history_size)
            eta.record_success(job.preset, job.provider, duration)
            # Ownership of this validated commit now belongs to storage.
            # Cancellation can still win before this point, including while
            # waiting for this lock. Ready becomes visible after the write.
            job.committing_ready = True
            try:
                await self._save_state(self._state(ready, completed, eta))
            finally:
                job.committing_ready = False
            self._last_completed, self._eta = completed, eta
            job.state, job.output = ready.state, ready.output
            job.caption, job.emotion = ready.caption, ready.emotion

    def try_admit(self, text='', turn_id=''):
        self._check_loop()
        if (type(text) is not str or len(text) > 12000 or '\0' in text
                or type(turn_id) is not str or turn_id and not _IDENTITY.fullmatch(turn_id)):
            raise PapError('BAD_REQUEST')
        self._limits(admission=True)
        job = _Job('pap_' + uuid4().hex, turn_id=turn_id, text=text)
        job.preset = self._cfg('preset', 'preset', 'cepat')
        self._jobs[job.id] = job
        keep = set(self._visible_jobs())
        self._jobs = {identity: existing for identity, existing in self._jobs.items() if existing in keep}
        if self._active is None:
            self._active = job
        else:
            job.state = 'queued'
            self._queue.append(job)
        self._emit(job)
        return Admission(job.id, job.nonce)

    def _admitted(self, admission):
        if not isinstance(admission, Admission):
            raise PapError('BAD_REQUEST')
        job = self._jobs.get(admission.id)
        if (job is None or job.nonce != admission._nonce or job.submitted
                or not job.reserved or job.cancel_event.is_set()):
            raise PapError('BAD_REQUEST')
        return job

    async def submit_job(self, plan, admission=None, turn_id=''):
        self._check_loop()
        if not isinstance(plan, ScenePlan):
            if isinstance(admission, Admission):
                job = self._jobs.get(admission.id)
                if job is not None and job.nonce == admission._nonce and not job.submitted:
                    await self.cancel(job.id)
            raise PapError('BAD_REQUEST')
        token = admission if admission is not None else self.try_admit(turn_id=turn_id)
        job = self._admitted(token)
        job.plan, job.submitted = plan, True
        self._pump()
        return job.id

    async def request(self, text, turn_id=''):
        admission = self.try_admit(text, turn_id)
        if not text.strip() or self.planner is None:
            await self.cancel(admission.id)
            raise PapError('BAD_REQUEST')
        job = self._admitted(admission)
        job.submitted = True
        self._pump()
        return job.id

    def _pump(self):
        if self._closing or self._bulk_cancelling or self.halted:
            return
        if self._active is None and self._queue:
            self._active = self._queue.popleft()
        job = self._active
        if job is not None and job.submitted and job.task is None:
            job.task = asyncio.create_task(self._run(job))

    def _emit(self, job=None):
        if self.on_event is None:
            return
        event = {'type': 'pap_job', 'job': job.public()} if job else {'type': 'pap_snapshot', **self.snapshot()}
        try:
            self.on_event(event)
        except Exception:
            pass  # Observers cannot change ownership or expose backend exceptions.

    def _fence(self, job):
        if job.cancel_event.is_set() or self._closing:
            raise PapError('CANCELLED')

    async def _resolve(self, job):
        value = self.resolver_factory()
        job.resolver = await value if inspect.isawaitable(value) else value
        if job.resolver is None:
            raise PapError('UNAVAILABLE')
        return job.resolver

    async def record_submission(self, job_id, prompt_id):
        """Durably retain an acknowledged provider identifier, never in public status."""
        self._check_loop()
        job = self._jobs.get(job_id)
        if (job is None or not job.started or job.state != 'generating'
                or type(prompt_id) is not str or not _PROMPT.fullmatch(prompt_id)):
            raise PapError('BAD_REQUEST')
        if job.submission is not None and job.submission.get('promptId', prompt_id) != prompt_id:
            raise PapError('BAD_REQUEST')
        job.submission = {**(job.submission or {}), 'promptId': prompt_id}
        await self._persist()

    async def _record_recovery_identity(self, job, submission):
        self._fence(job)
        if (job.provider not in ('comfyui', 'comfyui-managed') or job.state != 'generating'
                or job.submission is not None or not _recoverable(submission, job.provider)
                or 'promptId' in submission):
            raise PapError('BAD_REQUEST')
        job.submission = dict(submission)
        await self._persist()

    async def _operation(self, job, operation, deadline):
        try:
            self._fence(job)
        except BaseException:
            if inspect.iscoroutine(operation):
                operation.close()  # It has never started and owns no I/O yet.
            elif isinstance(operation, asyncio.Future):
                # An already-running task must remain owned despite the failed fence.
                job.tasks.add(operation)
                operation.add_done_callback(lambda done: self._observe_operation(job, done))
            raise
        task = asyncio.ensure_future(operation)
        job.tasks.add(task)
        task.add_done_callback(lambda done: self._observe_operation(job, done))
        cancelled = asyncio.create_task(job.cancel_event.wait())
        try:
            await asyncio.wait({task, cancelled}, timeout=max(0, deadline - self.monotonic()),
                               return_when=asyncio.FIRST_COMPLETED)
            self._fence(job)
            if self.monotonic() >= deadline or not task.done():
                raise PapError('TIMEOUT')
            return task.result()
        finally:
            cancelled.cancel()
            await asyncio.gather(cancelled, return_exceptions=True)

    def _observe_operation(self, job, task):
        if task.cancelled() or task in self._observed_errors:
            return
        self._observed_errors.add(task)
        error = task.exception()
        self._adopt_error(job.external_owners, error, exclude=self._io_owners)

    def _progress(self, job, progress):
        if job.cancel_event.is_set() or job.state != 'generating' or not isinstance(progress, dict):
            return
        phase = progress.get('phase')
        safe = {'phase': phase if phase in ('preparing', 'generating', 'validating', 'saving') else None,
                'percentage': None}
        value, maximum = progress.get('value'), progress.get('max')
        if _finite(value) and _finite(maximum) and maximum > 0:
            safe['percentage'] = min(100, round(value / maximum * 100))
        job.progress = safe
        self._emit(job)

    async def _wait_start(self, job):
        while True:
            self._fence(job)
            self._limits()
            delay = self._cooldown_remaining()
            if delay <= 0:
                return
            job.state = 'cooldown'
            self._emit(job)
            try:
                await asyncio.wait_for(job.cancel_event.wait(), timeout=min(delay, 60))
            except TimeoutError:
                pass

    async def _run(self, job):
        try:
            self._fence(job)
            self._limits()
            job.state = 'preparing'
            self._emit(job)
            await self._persist()
            preparation = self.monotonic() + self._readiness_budget()
            resolver = await self._operation(job, self._resolve(job), preparation)
            ready = await self._operation(job, resolver.prepare(cancel_event=job.cancel_event), preparation)
            if ready is False:
                raise PapError('UNAVAILABLE')
            provider = getattr(resolver, 'current_provider_name', None) or getattr(resolver, 'name', None)
            job.provider = provider if provider in _PROVIDERS else None
            callback = getattr(resolver, 'set_submission_callback', None)
            if callback is not None:
                async def record(prompt_id):
                    await self.record_submission(job.id, prompt_id)
                callback(record)
            recovery_callback = getattr(resolver, 'set_recovery_callback', None)
            if recovery_callback is not None and job.provider in ('comfyui', 'comfyui-managed'):
                async def record_identity(submission):
                    await self._record_recovery_identity(job, submission)
                recovery_callback(record_identity)
            if job.plan is None:
                job.state = 'planning'
                self._emit(job)
                planning = self.monotonic() + self._duration('planner_timeout_s', 'plannerTimeoutMs', 20)
                job.plan = await self._operation(
                    job, self.planner(job.text, cancel_event=job.cancel_event), planning)
                if not isinstance(job.plan, ScenePlan):
                    raise PapError('BAD_REQUEST')
            await self._wait_start(job)
            self._fence(job)
            self._limits()
            if type(job.preset) is not str or not _IDENTITY.fullmatch(job.preset):
                job.preset = 'cepat'
            job.eta = self._eta.estimate(job.preset, job.provider)
            # This durable conservative charge precedes any provider submission.
            job.reserved, job.started, job.state = False, True, 'submitting'
            self._daily_count += 1
            await self._persist()
            self._fence(job)
            beginning = self.monotonic()
            deadline = beginning + self._duration('job_timeout_s', 'jobTimeoutMs', 600)
            job.state = 'generating'
            self._emit(job)
            result = await self._operation(job, resolver.generate(
                job.plan.params, on_progress=lambda value: self._progress(job, value),
                cancel_event=job.cancel_event), deadline)
            if not isinstance(result, ImageResult):
                raise PapError('BAD_REQUEST')
            self._fence(job)
            if self.publisher is None:
                raise PapError('STORAGE')
            job.state = 'publishing'
            self._emit(job)
            output = await self._operation(job, self.publisher(result, job.id), deadline)
            if not isinstance(output, ImageOutput):
                raise PapError('BAD_REQUEST')
            if (type(output.token) is not str or not re.fullmatch(r'[a-f0-9]{32}\.(png|jpg|webp)', output.token)
                    or type(output.width) is not int or type(output.height) is not int
                    or not 0 < output.width <= 4096 or not 0 < output.height <= 4096
                    or output.seed is not None and (type(output.seed) is not int
                    or not 0 <= output.seed < 2**64)):
                raise PapError('BAD_REQUEST')
            caption = ''.join(char for char in job.plan.caption[:250]
                              if (ord(char) >= 32 or char in '\n\t')
                              and not 0xd800 <= ord(char) <= 0xdfff)
            emotion = job.plan.emotion
            if type(emotion) is not str or not re.fullmatch(r'[a-z_]{1,32}', emotion):
                emotion = 'netral'
            ready = replace(job, state='ready', output=output.public(), caption=caption, emotion=emotion)
            duration = result.timings.get('generateMs', (self.monotonic() - beginning) * 1000)
            await self._commit_ready(job, ready, duration)
            self._emit(job)
        except BaseException as error:
            code = 'CANCELLED' if job.cancel_event.is_set() or isinstance(error, asyncio.CancelledError) \
                else error.code if isinstance(error, PapError) else 'FAILED'
            self._adopt_error(job.external_owners, error, exclude=self._io_owners)
            job.error = code
            job.state = 'cancelled' if code == 'CANCELLED' else 'uncertain' if code == 'UNCERTAIN' else 'failed'
            job.cancel_event.set()
            job.output = None
            self._emit(job)
        finally:
            job.reserved = False
            clean = await self._cleanup(job)
            if not clean and job.state != 'ready' and _recoverable(job.submission):
                job.state = 'uncertain'
            if not clean or job.state == 'uncertain':
                if job.state == 'uncertain':
                    job.recovery = True
                self._retained.add(job)
                if not clean and job.state != 'ready':
                    job.error = 'CLEANUP'
                self._emit(job)
            if clean:
                self._forget_operations(job)
            # Text and prompts never enter the durable or reconnect record.
            job.text, job.plan = '', None
            if job.state != 'ready':
                try:
                    await self._persist()
                except PapError:
                    job.error = 'STORAGE'
                    self._emit(job)
            if self._active is job:
                self._active = None
            self._pump()

    async def _bounded(self, task, timeout):
        done, _ = await asyncio.wait({task}, timeout=timeout)
        if not done or task.cancelled():
            return False
        try:
            return task.result() is not False
        except BaseException:
            return False

    async def _call_cleanup(self, function):
        value = function() if inspect.iscoroutinefunction(function) else await asyncio.to_thread(function)
        return await value if inspect.isawaitable(value) else value

    def _new_cleanup_task(self, job, function):
        task = asyncio.create_task(self._call_cleanup(function))
        job.tasks.add(task)
        task.add_done_callback(lambda done: self._observe_operation(job, done))
        return task

    def _observe_cleanup_before_replace(self, job, task):
        if task is not None and task.done():
            self._observe_operation(job, task)

    def _forget_operations(self, job):
        # Completed Task.result() may hold large encoded images or provider transports.
        job.tasks.clear()
        job.owner_tasks.clear()
        job.cancel_task = job.release_task = None
        job.resolver = None

    async def _cleanup(self, job, retry=False):
        async with self._cleanup_lock:
            if job.recovery and job.resolver is None and not job.tasks and not job.external_owners:
                return False
            timeout = self._duration('cleanup_timeout_s', 'cleanupTimeoutMs', 2)
            resolver = job.resolver
            if resolver is not None:
                if job.cancel_event.is_set():
                    if job.cancel_task is None or retry and job.cancel_task.done():
                        self._observe_cleanup_before_replace(job, job.cancel_task)
                        job.cancel_task = self._new_cleanup_task(job, resolver.cancel)
                    if not await self._bounded(job.cancel_task, timeout):
                        return False
            pending = {task for task in job.tasks if not task.done()}
            if pending:
                _, pending = await asyncio.wait(pending, timeout=timeout)
            # A late factory can deliver a resolver during that join.
            resolver = job.resolver
            if resolver is not None and job.cancel_event.is_set() and job.cancel_task is None:
                job.cancel_task = self._new_cleanup_task(job, resolver.cancel)
                if not await self._bounded(job.cancel_task, timeout):
                    return False
            if resolver is not None and not job.release_confirmed:
                if job.release_task is None or retry and job.release_task.done():
                    self._observe_cleanup_before_replace(job, job.release_task)
                    job.release_task = self._new_cleanup_task(job, resolver.release)
                job.release_confirmed = await self._bounded(job.release_task, timeout)
            if job.external_owners:
                for owner in list(job.external_owners):
                    cleanup = (getattr(owner, 'aclose', None) or getattr(owner, 'close', None)
                               or getattr(owner, 'release', None))
                    if isinstance(owner, asyncio.Task):
                        # Actual operations, including threads, must settle before cleanup proof.
                        if owner.done():
                            if not owner.cancelled():
                                self._adopt_error(job.external_owners, owner.exception(),
                                                  exclude=self._io_owners)
                            job.external_owners.remove(owner)
                            continue
                        return False
                    if cleanup is None:
                        return False
                    task = job.owner_tasks.get(id(owner))
                    if task is None or retry and task.done():
                        self._observe_cleanup_before_replace(job, task)
                        task = self._new_cleanup_task(job, cleanup)
                        job.owner_tasks[id(owner)] = task
                    if await self._bounded(task, timeout):
                        job.external_owners.remove(owner)
            return (not any(not task.done() for task in job.tasks) and not job.external_owners
                    and (resolver is None or job.release_confirmed))

    async def cancel(self, job_id=None):
        self._check_loop()
        identity = job_id.id if isinstance(job_id, Admission) else job_id
        job = self._jobs.get(identity) if identity is not None else self._active
        if job is not None and job.state == 'uncertain' and _recoverable(job.submission):
            async with self._recovery_lock:
                if job.state != 'uncertain':
                    return False
                job.discard = True
                await self._persist()
                return True
        if job is None or job.state in _TERMINAL or job.committing_ready:
            return False
        job.cancel_event.set()
        job.reserved = False
        if _recoverable(job.submission):
            job.discard = True
            await self._persist()
        if job.task is None:
            job.state, job.error = 'cancelled', 'CANCELLED'
            job.text, job.plan = '', None
            if self._active is job:
                self._active = None
            elif job in self._queue:
                self._queue.remove(job)
            self._emit(job)
            await self._persist()
            self._pump()
        # Running cancellation remains owned by _run; no await on provider I/O here.
        return True

    async def retry_cleanup(self):
        self._check_loop()
        async with self._recovery_lock:
            for job in list(self._retained):
                if job.task is not None and not job.task.done():
                    continue
                if await self._cleanup(job, retry=True):
                    self._forget_operations(job)
                    if job.state != 'uncertain':
                        self._retained.discard(job)
                if (not self._closing and not self._storage_failed and job.recovery
                        and not job.tasks and not job.external_owners and job.resolver is None
                        and _recoverable(job.submission)):
                    await self._recover_job(job)
        pending = {task for task in self._io_tasks if not task.done()}
        if pending:
            await asyncio.wait(pending, timeout=self._duration('cleanup_timeout_s', 'cleanupTimeoutMs', 2))
        if self._closing and not self._io_tasks:
            await self._close_storage(retry=True)
            await self._cleanup_io_owners(retry=True)
            return self._shutdown_clean()
        if not self._io_tasks:
            await self._cleanup_io_owners(retry=True)
        if not self._retained and not self._io_tasks and not self._io_owners and not self._storage_failed:
            await self._persist()
            self._pump()
            return True
        return False

    async def _recover_job(self, job):
        job.cancel_event.clear()
        deadline = self.monotonic() + 2 * self._duration('health_timeout_s', 'healthTimeoutMs', 10)
        recovered = None
        try:
            if not job.discard and self.recover_output is not None:
                recovered = await self._operation(
                    job, self.recover_output(job.id, job.submission['seed']), deadline)
            managed = 'managedRun' in job.submission
            if recovered is None or managed:
                local = recovered if managed and isinstance(recovered, ImageOutput) else None
                recovered = None
                resolver = await self._operation(job, self._resolve(job), deadline)
                recover = getattr(resolver, 'recover_submission', None)
                if recover is None:
                    return
                # A local PAP copy alone cannot establish that the managed
                # process has exited. Ask the provider for its exit proof first.
                recovered = await self._operation(job, recover(
                    dict(job.submission), discard=job.discard or local is not None), deadline)
                if local is not None:
                    recovered = local if recovered == 'cancelled' else None
                if isinstance(recovered, ImageResult):
                    if self.publisher is None or job.discard:
                        return
                    recovered = await self._operation(job, self.publisher(recovered, job.id), deadline)
        except Exception as error:
            self._adopt_error(job.external_owners, error, exclude=self._io_owners)
        finally:
            clean = await self._cleanup(job)
            if clean:
                self._forget_operations(job)
        if not clean or self._closing:
            return
        completed = None
        if isinstance(recovered, ImageOutput) and not job.discard:
            resolved = replace(job, state='ready', output=recovered.public(), error=None)
            completed = self.clock() * 1000
        elif recovered in ('failed', 'cancelled'):
            resolved = replace(job, state=recovered, error='FAILED' if recovered == 'failed' else 'CANCELLED')
        else:
            return
        try:
            await self._persist(resolved, completed)
        except PapError:
            job.error = 'STORAGE'
            return
        job.state, job.output, job.error = resolved.state, resolved.output, resolved.error
        if completed is not None:
            self._last_completed = completed
        job.recovery = False
        self._retained.discard(job)
        self._emit(job)

    async def cancel_all(self):
        """Fence every owned request before any asynchronous cancellation work."""
        self._check_loop()
        jobs = [job for job in self._jobs.values() if job.state not in _TERMINAL and not job.committing_ready]
        if not jobs:
            return False
        self._bulk_cancelling = True
        for job in jobs:
            job.cancel_event.set()
            job.reserved = False
            if _recoverable(job.submission):
                job.discard = True
        try:
            for job in jobs:
                await self.cancel(job.id)
        finally:
            self._bulk_cancelling = False
            self._pump()
        return True

    async def reconcile(self, job_id, outcome='failed', *, cleanup_confirmed=False):
        """Record externally established cleanup of an interrupted accepted job.

        The caller must establish provider cleanup through an explicit native
        reconciliation flow. No quota refund, provider call or retry is implied.
        A ready result requires fresh validated publication, so is not admitted here.
        """
        self._check_loop()
        job = self._jobs.get(job_id)
        if (job is None or not job.recovery or outcome not in ('failed', 'cancelled')
                or cleanup_confirmed is not True):
            return False
        if (job.resolver is not None or job.external_owners
                or any(not task.done() for task in job.tasks)):
            return False  # External evidence cannot release still-owned live operations.
        job.state, job.error = outcome, 'FAILED' if outcome == 'failed' else 'CANCELLED'
        await self._persist()
        job.recovery = False
        self._retained.discard(job)
        self._emit(job)
        self._pump()
        return True

    async def close(self):
        if self._loop is not asyncio.get_running_loop():
            raise PapError('UNAVAILABLE')
        self._closing = True
        for job in list(self._jobs.values()):
            if job.state not in _TERMINAL and not job.committing_ready:
                job.cancel_event.set()
                job.reserved = False
                if job.task is None:
                    job.state, job.error = 'cancelled', 'CANCELLED'
                    job.text, job.plan = '', None
        tasks = {job.task for job in self._jobs.values() if job.task is not None and not job.task.done()}
        timeout = self._duration('cleanup_timeout_s', 'cleanupTimeoutMs', 2)
        if tasks:
            _, pending = await asyncio.wait(tasks, timeout=timeout * 3 + 1)
            for job in self._jobs.values():
                if job.task in pending:
                    self._retained.add(job)
        if self._io_tasks:
            await asyncio.wait(set(self._io_tasks), timeout=timeout)
        if self._opened and not self._storage_failed and not self._storage_closed:
            try:
                await self._persist()
            except PapError:
                pass
        if not self._io_tasks:
            await self._close_storage(retry=True)
            await self._cleanup_io_owners(retry=True)
        self._queue.clear()
        return self._shutdown_clean()

    def _shutdown_clean(self):
        # Recovery records still block admission. A restored record has no
        # local ownership even when it lacks enough metadata for reconciliation.
        return self._storage_closed and not any(
            not isinstance(owner, _Job) or not owner.recovery
            or not (owner.restored_recovery or _recoverable(owner.submission))
            or owner.resolver is not None or owner.external_owners
            or any(not task.done() for task in owner.tasks)
            or owner.task is not None and not owner.task.done()
            for owner in self.retained_owners)

    async def _close_storage(self, retry=False):
        if self._storage_closed:
            return True
        if any(job.task is not None and not job.task.done() for job in self._jobs.values()):
            return False
        close = getattr(self.storage, 'close', None)
        if close is None:
            self._storage_closed = True
            return True
        if self._storage_close_task is None or retry and self._storage_close_task.done():
            if self._storage_close_task is not None:
                self._observe_io(self._storage_close_task)
            self._storage_close_owners = tuple(getattr(self.storage, 'retained_owners', ()))
            self._storage_close_task = asyncio.create_task(asyncio.to_thread(close))
            self._io_tasks.add(self._storage_close_task)
            self._storage_close_task.add_done_callback(self._observe_io)
        self._storage_closed = await self._bounded(self._storage_close_task, self._duration(
            'cleanup_timeout_s', 'cleanupTimeoutMs', 2))
        if self._storage_close_task.done():
            self._observe_io(self._storage_close_task)
            # Storage's successful removal of a previously advertised owner is
            # its actual close proof. Avoid closing the same native handle twice.
            remaining = tuple(getattr(self.storage, 'retained_owners', ()))
            if not self._storage_close_task.cancelled() and self._storage_close_task.exception() is None:
                for owner in self._storage_close_owners:
                    if not any(owner is current for current in remaining):
                        self._io_owners = [current for current in self._io_owners if current is not owner]
        return self._storage_closed

    async def _cleanup_io_owners(self, retry=False):
        if self._io_tasks or any(job.task is not None and not job.task.done()
                                 for job in self._jobs.values()):
            return False
        timeout = self._duration('cleanup_timeout_s', 'cleanupTimeoutMs', 2)
        for owner in list(self._io_owners):
            if any(owner is current for current in getattr(self.storage, 'retained_owners', ())):
                continue  # Storage retains this owner's close proof and performs its own retry.
            if isinstance(owner, asyncio.Task):
                if not owner.done():
                    continue
                if not owner.cancelled():
                    self._adopt_error(self._io_owners, owner.exception())
                self._io_owners = [current for current in self._io_owners if current is not owner]
                continue
            cleanup = (getattr(owner, 'aclose', None) or getattr(owner, 'close', None)
                       or getattr(owner, 'release', None))
            if cleanup is None:
                continue
            task = self._io_owner_tasks.get(id(owner))
            if task is None or retry and task.done():
                if task is not None and not task.cancelled():
                    self._adopt_error(self._io_owners, task.exception())
                task = asyncio.create_task(self._call_cleanup(cleanup))
                self._io_owner_tasks[id(owner)] = task
                task.add_done_callback(self._observe_io_owner)
            if await self._bounded(task, timeout):
                self._io_owners = [current for current in self._io_owners if current is not owner]
                self._io_owner_tasks.pop(id(owner), None)
        return not self._io_owners

    def _observe_io_owner(self, task):
        if not task.cancelled() and task not in self._observed_errors:
            self._observed_errors.add(task)
            self._adopt_error(self._io_owners, task.exception())

    def _visible_jobs(self):
        values = list(self._jobs.values())
        important = [job for job in values if job.state not in _TERMINAL or job in self._retained]
        capacity = max(0, 100 - len(important))
        finished = [job for job in values if job not in important][-capacity:] if capacity else []
        selected = set(important + finished)
        return [job for job in values if job in selected]

    def snapshot(self):
        self._reset_day()
        return {'jobs': [job.public() for job in self._visible_jobs()],
                'activeJobId': self._active.id if self._active else None,
                'quota': {'date': self._today, 'count': self._daily_count,
                          'reserved': sum(job.reserved for job in self._jobs.values()),
                          'limit': self._cfg('daily_limit', 'dailyLimit', 20)},
                'cooldownSeconds': self._cooldown_remaining(), 'halted': self.halted,
                'retainedOwnerCount': len(self.retained_owners)}

    def snapshots(self):
        return self.snapshot()
