"""Owned avatar settings work; Qt performs no filesystem admission or writes."""

from concurrent.futures import Future, ThreadPoolExecutor
from copy import deepcopy
from dataclasses import dataclass
import json
import math
from pathlib import Path, PurePosixPath, PureWindowsPath
import re
from threading import Event
import time
import uuid

from PySide6.QtCore import QObject, QThread, QTimer, Signal

from .renderer_selection import renderer_selection


MAX_RESULT_BYTES = 1024 * 1024
_RETAINED_RUNTIMES = {}
_CODES = {'OK', 'FAILED', 'CANCELLED', 'TIMEOUT', 'CLOSED', 'BUSY', 'INVALID_REQUEST',
          'INVALID_SOURCE', 'INVALID_MODEL', 'STORAGE', 'CONFLICT', 'RECOVERY_REQUIRED',
          'CLEANUP', 'PROTOCOL'}
_OPERATIONS = {'load', 'recover', 'discover', 'import', 'validate', 'save'}


class AvatarSettingsRuntimeError(RuntimeError):
    def __init__(self, code='FAILED'):
        self.code = code if code in _CODES else 'FAILED'
        super().__init__({'CLOSED': 'Avatar settings are closed.',
                          'BUSY': 'Avatar work still owns its worker. Wait or retry cleanup.',
                          'INVALID_REQUEST': 'Invalid avatar settings request.'}.get(
                              self.code, 'Avatar settings could not be completed.'))


def _path(value, *, empty=False):
    if isinstance(value, Path):
        value = str(value)
    if type(value) is not str or '\0' in value or len(value) > 4096:
        raise AvatarSettingsRuntimeError('INVALID_REQUEST')
    if empty and not value:
        return ''
    selected = Path(value)
    if (not value or not selected.is_absolute() or '..' in selected.parts
            or selected == Path(selected.anchor)):
        raise AvatarSettingsRuntimeError('INVALID_REQUEST')
    return str(selected)


def _candidate(value):
    if (type(value) is not str or not value or len(value) > 4096
            or any(character in value for character in ('\0', '\\', ':'))
            or PureWindowsPath(value).drive or PurePosixPath(value).is_absolute()
            or any(part in ('', '.', '..') for part in value.split('/'))
            or not value.endswith('.model3.json')):
        raise AvatarSettingsRuntimeError('INVALID_REQUEST')
    return value


def _revision(value):
    if type(value) is not str or re.fullmatch(r'[0-9a-f]{64}', value) is None:
        raise AvatarSettingsRuntimeError('INVALID_REQUEST')
    return value


def _payload(operation, value):
    fields = {'load': set(), 'recover': set(), 'discover': {'source'},
              'import': {'source', 'candidate'}, 'validate': {'model_path', 'renderer'},
              'save': {'model_path', 'renderer', 'expected'}}
    if operation not in fields or set(value) != fields[operation]:
        raise AvatarSettingsRuntimeError('INVALID_REQUEST')
    result = deepcopy(value)
    if 'source' in result:
        result['source'] = _path(result['source'])
    if 'candidate' in result:
        result['candidate'] = _candidate(result['candidate'])
    if 'model_path' in result:
        result['model_path'] = _path(result['model_path'])
        try:
            result['renderer'] = renderer_selection(result['renderer'])
        except (ValueError, TypeError, RecursionError):
            raise AvatarSettingsRuntimeError('INVALID_REQUEST') from None
    if 'expected' in result:
        result['expected'] = _revision(result['expected'])
    return result


def _bounded_json(value):
    """Strict finite JSON admission occurs on the worker before publication."""
    def admit(item, depth=0):
        if depth > 32:
            raise ValueError()
        if item is None or type(item) in (str, bool, int):
            return
        if type(item) is float and math.isfinite(item):
            return
        if type(item) is list:
            for child in item:
                admit(child, depth + 1)
            return
        if type(item) is dict and all(type(key) is str for key in item):
            for child in item.values():
                admit(child, depth + 1)
            return
        raise ValueError()
    admit(value)
    encoded = json.dumps(value, allow_nan=False, ensure_ascii=False).encode('utf-8')
    if len(encoded) > MAX_RESULT_BYTES:
        raise ValueError()


def _result(operation, value):
    if type(value) is not dict:
        raise ValueError()
    _bounded_json(value)
    if operation in ('load', 'recover', 'save'):
        if set(value) != {'avatar_path', 'renderer', 'revision', 'progress'}:
            raise ValueError()
        value = deepcopy(value)
        value['avatar_path'] = _path(value['avatar_path'], empty=True)
        value['renderer'] = renderer_selection(value['renderer'])
        _revision(value['revision'])
        progress = value['progress']
        from amika.setup.progress import STEP_NAMES
        if (type(progress) is not dict or set(progress) !=
                {'schemaVersion', 'language', 'avatarPath', 'completedSteps'}
                or type(progress['schemaVersion']) is not int or progress['schemaVersion'] != 1
                or progress['language'] not in ('id', 'en')
                or progress['avatarPath'] != value['avatar_path']
                or type(progress['completedSteps']) is not list
                or any(type(step) is not str or step not in STEP_NAMES
                       for step in progress['completedSteps'])
                or len(set(progress['completedSteps'])) != len(progress['completedSteps'])):
            raise ValueError()
    elif operation == 'discover':
        if (set(value) != {'source', 'kind', 'candidates'} or value['kind'] not in ('folder', 'zip')
                or type(value['candidates']) is not list or not 1 <= len(value['candidates']) <= 4096
                or len(set(value['candidates'])) != len(value['candidates'])):
            raise ValueError()
        _path(value['source'])
        for candidate in value['candidates']:
            _candidate(candidate)
    elif operation == 'import':
        if (set(value) != {'model_path', 'import_id', 'file_count', 'total_bytes', 'receipt_sha256'}
                or type(value['import_id']) is not str
                or re.fullmatch(r'[0-9a-f]{32}', value['import_id']) is None
                or type(value['file_count']) is not int or not 1 <= value['file_count'] <= 4098
                or type(value['total_bytes']) is not int or not 1 <= value['total_bytes'] <= 512 * 1024 * 1024):
            raise ValueError()
        _path(value['model_path'])
        _revision(value['receipt_sha256'])
    elif operation == 'validate':
        if set(value) != {'model_path', 'renderer', 'reference_count', 'expression_count',
                          'motion_group_count'}:
            raise ValueError()
        _path(value['model_path'])
        value = deepcopy(value)
        value['renderer'] = renderer_selection(value['renderer'])
        for key in ('reference_count', 'expression_count', 'motion_group_count'):
            if type(value[key]) is not int or not 0 <= value[key] <= 4096:
                raise ValueError()
    return deepcopy(value)


def _default_validate(model_path, renderer):
    from .file_worker import _validate_selection_model
    descriptor, selected = _validate_selection_model(Path(model_path), renderer)
    return {'model_path': str(descriptor.path), 'renderer': selected,
            'reference_count': len(descriptor.references),
            'expression_count': len(descriptor.expressions),
            'motion_group_count': len(descriptor.motion_groups)}


def _default_discover(source, *, cancelled=None):
    from .character_policy import is_witch_avatar
    from .import_store import AvatarImportError, discover_avatar
    value = _result('discover', discover_avatar(source, cancelled=cancelled))
    value['candidates'] = [candidate for candidate in value['candidates']
                           if is_witch_avatar(candidate)]
    if not value['candidates']:
        raise AvatarImportError('invalid_source')
    return value


def _default_import(root, source, candidate, *, cancelled=None):
    from .character_policy import require_witch_avatar
    from .import_store import import_avatar
    require_witch_avatar(candidate)
    return import_avatar(root, source, candidate, cancelled=cancelled)


def _bind_result(root, operation, payload, value):
    """Results cannot redirect an explicitly selected source or model."""
    if operation == 'discover' and Path(value['source']) != Path(payload['source']):
        raise ValueError()
    if operation in ('save', 'validate'):
        key = 'avatar_path' if operation == 'save' else 'model_path'
        if Path(value[key]) != Path(payload['model_path']):
            raise ValueError()
        expected, actual = payload['renderer'], value['renderer']
        if expected['backend'] != actual['backend']:
            raise ValueError()
        if expected['backend'] == 'native-core':
            if any(expected[key] != actual[key] for key in
                   ('core_dll', 'core_sha256', 'shader_dir', 'bank_directory', 'framing')):
                raise ValueError()
            if expected['bank'] is not None and expected['bank'] != actual['bank']:
                raise ValueError()
    if operation == 'import':
        owned = root / 'avatar-imports' / value['import_id']
        selected = Path(value['model_path'])
        if selected == owned or not selected.is_relative_to(owned):
            raise ValueError()


def _error_code(error):
    code = getattr(error, 'code', 'FAILED')
    if type(code) is str and code.upper() in _CODES:
        return code.upper()
    if isinstance(error, OSError):
        return 'STORAGE'
    if isinstance(error, ValueError):
        return 'INVALID_MODEL'
    return 'FAILED'


def _error_owners(error):
    owners, seen, pending = [], set(), [error]
    while pending and len(seen) < 32:
        current = pending.pop()
        if current is None or id(current) in seen:
            continue
        seen.add(id(current))
        candidates = [getattr(current, 'owner', None)]
        for name in ('owners', 'retained_owners'):
            items = getattr(current, name, ())
            if isinstance(items, (tuple, list)):
                candidates.extend(items[:4096])
        for owner in candidates:
            if owner is not None and all(owner is not item for item in owners):
                owners.append(owner)
        pending.extend((getattr(current, '__cause__', None), getattr(current, '__context__', None)))
    return tuple(owners)


@dataclass(frozen=True)
class _Outcome:
    value: object = None
    code: str = 'OK'
    owners: tuple = ()
    cleaned: tuple = ()
    completed_at: float = 0.


@dataclass
class _Request:
    request_id: str
    operation: str
    cancelled: Event
    future: Future
    deadline: float
    terminal: str | None = None


def _run_operation(root, clock, functions, operation, payload, cancelled, owners):
    """The executor owns data and functions, never the native QObject wrapper."""
    discover, importer, reader, saver, validator = functions
    cleaned = []
    try:
        if operation in ('recover', 'cleanup'):
            remaining = []
            for owner in owners:
                cleanup = getattr(owner, 'retry_cleanup', None) or getattr(owner, 'cleanup', None)
                if callable(cleanup) and cleanup() is True:
                    cleaned.append(owner)
                else:
                    remaining.append(owner)
            if remaining:
                return _Outcome(code='CLEANUP', owners=tuple(remaining), cleaned=tuple(cleaned),
                                completed_at=clock())
            if operation == 'cleanup':
                return _Outcome(cleaned=tuple(cleaned), completed_at=clock())
        if cancelled.is_set() and operation != 'save':
            return _Outcome(code='CANCELLED', cleaned=tuple(cleaned), completed_at=clock())
        if operation in ('load', 'recover'):
            if operation == 'recover':
                from .import_recovery import recover_imports
                recover_imports(root, cancelled=cancelled)
                if cancelled.is_set():
                    return _Outcome(code='CANCELLED', cleaned=tuple(cleaned), completed_at=clock())
            if reader is None:
                from .selection_store import read_avatar_settings
                reader = read_avatar_settings
            value = reader(root, explicit_recovery=operation == 'recover')
        elif operation == 'save':
            if saver is None:
                from .selection_store import save_avatar_settings
                saver = save_avatar_settings
            value = saver(root, payload['model_path'], payload['renderer'], expected=payload['expected'])
        elif operation == 'discover':
            if discover is None:
                discover = _default_discover
            value = discover(payload['source'], cancelled=cancelled)
        elif operation == 'import':
            if importer is None:
                importer = _default_import
            value = importer(root, payload['source'], payload['candidate'], cancelled=cancelled)
        elif operation == 'validate':
            if validator is None:
                from .character_policy import require_witch_avatar, require_witch_profile
                require_witch_avatar(payload['model_path'])
                require_witch_profile(payload['renderer'])
            if validator is None and Path(payload['model_path']).is_relative_to(root / 'avatar-imports'):
                from .import_store import admit_imported_avatar
                admit_imported_avatar(root, payload['model_path'])
            value = (validator or _default_validate)(payload['model_path'], payload['renderer'])
        else:
            raise AvatarSettingsRuntimeError('INVALID_REQUEST')
        try:
            value = _result(operation, value)
            _bind_result(root, operation, payload, value)
        except (AvatarSettingsRuntimeError, ValueError, TypeError, RecursionError, UnicodeError):
            return _Outcome(code='PROTOCOL', cleaned=tuple(cleaned), completed_at=clock())
        return _Outcome(value=value, cleaned=tuple(cleaned), completed_at=clock())
    except BaseException as error:
        return _Outcome(code=_error_code(error), owners=_error_owners(error), cleaned=tuple(cleaned),
                        completed_at=clock())


class AvatarSettingsRuntime(QObject):
    """One actual worker owner; cancelled previews never publish late results.

    Explicit saves remain admitted after cancel, timeout or close. A timeout
    reports uncertainty immediately; the same request later publishes its one
    durable result. The native owner is detached and strongly retained while
    work or importer cleanup remains outstanding.
    """

    event = Signal(object)

    def __init__(self, parent=None, *, root, executor=None, timeout=60.0, poll_interval=15,
                 clock=time.monotonic, discover=None, importer=None, reader=None,
                 saver=None, validator=None):
        super().__init__(parent)
        self.root = Path(_path(root))
        if (type(timeout) not in (int, float) or not math.isfinite(timeout)
                or not 0.01 <= timeout <= 120 or type(poll_interval) is not int
                or not 1 <= poll_interval <= 1000 or not callable(clock)):
            raise AvatarSettingsRuntimeError('INVALID_REQUEST')
        self.timeout, self._clock = timeout, clock
        self._discover, self._importer, self._reader = discover, importer, reader
        self._saver, self._validator = saver, validator
        self._executor = executor
        self._owns_executor = executor is None
        self._executor_closed = False
        self._active = None
        self._owners = []
        self._polling = False
        self.closed = False
        self.timer = QTimer(self)
        self.timer.setInterval(poll_interval)
        self.timer.timeout.connect(self.tick)

    def _gui(self):
        if QThread.currentThread() != self.thread():
            raise RuntimeError('Avatar controller methods require its Qt thread.')

    @property
    def pending_save(self):
        return (self._active.request_id if self._active is not None
                and self._active.operation == 'save' else None)

    @property
    def retained_owners(self):
        return tuple(self._owners)

    def _threads_pending(self):
        return (self._owns_executor and self._executor_closed and self._executor is not None
                and any(thread.is_alive() for thread in self._executor._threads))

    @property
    def busy(self):
        return self._active is not None or bool(self._owners) or bool(self._threads_pending())

    @property
    def work_pending(self):
        """Distinguish actual worker proof from retryable retained cleanup owners."""
        return self._active is not None or bool(self._threads_pending())

    def _retain(self):
        self.setParent(None)
        _RETAINED_RUNTIMES[id(self)] = self

    def _executor_ready(self):
        if self._executor is None:
            self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix='amika-avatar-settings')
        if self._executor_closed:
            raise AvatarSettingsRuntimeError('CLOSED')
        return self._executor

    def submit(self, operation, **payload):
        self._gui()
        if self.closed:
            raise AvatarSettingsRuntimeError('CLOSED')
        if operation not in _OPERATIONS:
            raise AvatarSettingsRuntimeError('INVALID_REQUEST')
        admitted = _payload(operation, payload)
        if self._active is not None or self._owners and operation != 'recover':
            raise AvatarSettingsRuntimeError('BUSY')
        return self._start(operation, admitted)

    def _start(self, operation, payload):
        request_id, cancelled = uuid.uuid4().hex, Event()
        deadline = self._clock() + self.timeout
        self._retain()
        try:
            functions = (self._discover, self._importer, self._reader, self._saver, self._validator)
            future = self._executor_ready().submit(_run_operation, self.root, self._clock, functions,
                                                  operation, deepcopy(payload), cancelled,
                                                  tuple(self._owners))
        except BaseException as error:
            future = Future()
            future.set_result(_Outcome(code=_error_code(error), owners=_error_owners(error),
                                       completed_at=self._clock()))
        self._active = _Request(request_id, operation, cancelled, future, deadline)
        self.timer.start()
        # Callers receive the identity before a timer emits even a fast failure.
        return request_id

    def _emit(self, request, status, value=None, code='OK'):
        self.event.emit({'request_id': request.request_id, 'operation': request.operation,
                         'status': status, 'value': deepcopy(value),
                         'code': code if code in _CODES else 'FAILED'})

    def cancel(self):
        self._gui()
        request = self._active
        if request is None or request.operation in ('save', 'cleanup') or request.terminal is not None:
            return False
        request.terminal = 'cancelled'
        request.cancelled.set()
        request.future.cancel()
        self._emit(request, 'cancelled', code='CANCELLED')
        return True

    def _finish(self, request, outcome):
        for cleaned in outcome.cleaned:
            self._owners = [owner for owner in self._owners if owner is not cleaned]
        for owner in outcome.owners:
            if all(owner is not item for item in self._owners):
                self._owners.append(owner)
        if request.operation == 'cleanup':
            return
        if (request.operation != 'save' and request.terminal is None
                and outcome.completed_at > request.deadline):
            request.terminal = 'timeout'
            request.cancelled.set()
            self._emit(request, 'timeout', code='TIMEOUT')
        if request.operation == 'save' or request.terminal is None and not self.closed:
            self._emit(request, 'ok' if outcome.code == 'OK' else
                       'cancelled' if outcome.code == 'CANCELLED' else 'failed',
                       outcome.value if outcome.code == 'OK' else None, outcome.code)
        elif outcome.owners and not self.closed:
            self._emit(request, 'failed', code='CLEANUP')

    def _close_executor(self):
        if (self.closed and self._active is None and not self._owners and self._owns_executor
                and self._executor is not None and not self._executor_closed):
            self._executor.shutdown(wait=False, cancel_futures=False)
            self._executor_closed = True

    def tick(self):
        self._gui()
        if self._polling:
            return
        self._polling = True
        try:
            request = self._active
            if request is not None:
                if request.future.done():
                    try:
                        outcome = request.future.result()
                        if not isinstance(outcome, _Outcome):
                            outcome = _Outcome(code='PROTOCOL', completed_at=self._clock())
                    except BaseException as error:
                        outcome = _Outcome(code='CANCELLED' if request.future.cancelled() else _error_code(error),
                                           owners=_error_owners(error), completed_at=self._clock())
                    self._active = None
                    self._finish(request, outcome)
                elif request.terminal is None and self._clock() >= request.deadline:
                    request.terminal = 'timeout'
                    if request.operation != 'save':
                        request.cancelled.set()
                        request.future.cancel()
                    self._emit(request, 'timeout', code='TIMEOUT')
            self._close_executor()
        finally:
            self._polling = False
            if self.busy:
                self._retain()
                self.timer.start()
            else:
                self.timer.stop()
                _RETAINED_RUNTIMES.pop(id(self), None)

    def shutdown(self, timeout=1.0):
        """Close within the explicit budget, retaining uncertain owners for retry."""
        self._gui()
        if (type(timeout) not in (int, float) or not math.isfinite(timeout)
                or not 0 <= timeout <= 120):
            raise AvatarSettingsRuntimeError('INVALID_REQUEST')
        self.closed = True
        self.cancel()
        if self._active is None and self._owners:
            self._start('cleanup', {})
        deadline = time.monotonic() + timeout
        self.tick()
        while self.busy and time.monotonic() < deadline:
            request = self._active
            if request is not None:
                try:
                    request.future.result(timeout=min(.01, max(0., deadline - time.monotonic())))
                except BaseException:
                    pass
            elif self._threads_pending():
                time.sleep(min(.001, max(0., deadline - time.monotonic())))
            else:
                break
            self.tick()
        return not self.busy

    def close(self):
        return self.shutdown(0.)


def retained_avatar_runtimes():
    """Inspect actual retained controller roots without touching their files."""
    return tuple(_RETAINED_RUNTIMES.values())
