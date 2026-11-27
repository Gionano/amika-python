"""Off-thread admission, cancellation fences and durable avatar save ownership."""

from concurrent.futures import Future, ThreadPoolExecutor
from copy import deepcopy
import json
import os
from pathlib import Path
import subprocess
import sys
from threading import Event, get_ident
import time

import pytest
from PySide6.QtCore import QCoreApplication, QEvent
from PySide6.QtWidgets import QApplication, QWidget

from amika.avatar import import_recovery
from amika.avatar.settings_runtime import (AvatarSettingsRuntime, AvatarSettingsRuntimeError,
                                           retained_avatar_runtimes, _run_operation)


def snapshot(root, model=None):
    path = str(model) if model is not None else ''
    return {'avatar_path': path, 'renderer': {'backend': 'legacy'}, 'revision': 'a' * 64,
            'progress': {'schemaVersion': 1, 'language': 'en', 'avatarPath': path,
                         'completedSteps': ['avatar'] if path else []}}


def discovered(source):
    return {'source': str(source), 'kind': 'folder', 'candidates': ['model/one.model3.json']}


def imported(root):
    return {'model_path': str(root / 'avatar-imports' / ('b' * 32) / 'one.model3.json'),
            'import_id': 'b' * 32, 'file_count': 3, 'total_bytes': 123, 'receipt_sha256': 'c' * 64}


def validated(model, renderer):
    return {'model_path': str(model), 'renderer': deepcopy(renderer), 'reference_count': 2,
            'expression_count': 0, 'motion_group_count': 1}


def wait(owner, predicate=lambda runtime: not runtime.busy, timeout=2):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        owner.tick()
        if predicate(owner):
            return
        time.sleep(.002)
    owner.tick()
    assert predicate(owner)


@pytest.fixture
def make_owner(tmp_path):
    application = QApplication.instance() or QApplication([])
    owners = []
    def make(**options):
        defaults = {'reader': lambda root, **kwargs: snapshot(root),
                    'saver': lambda root, model, renderer, **kwargs: snapshot(root, model),
                    'discover': lambda source, **kwargs: discovered(source),
                    'importer': lambda root, source, candidate, **kwargs: imported(root),
                    'validator': validated}
        defaults.update(options)
        owner = AvatarSettingsRuntime(root=tmp_path, **defaults)
        owners.append(owner)
        return owner
    yield make
    for owner in owners:
        assert owner.shutdown(2)
        owner.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    application.processEvents()


def test_constructor_is_inert_and_all_operations_run_off_qt(make_owner, tmp_path):
    threads, calls, events = [], [], []
    def reader(root, *, explicit_recovery):
        threads.append(get_ident())
        calls.append(('read', explicit_recovery))
        return snapshot(root)
    def discover(source, **kwargs):
        threads.append(get_ident())
        calls.append(('discover', source))
        return discovered(source)
    def importer(root, source, candidate, **kwargs):
        threads.append(get_ident())
        calls.append(('import', source, candidate))
        return imported(root)
    def validator(model, renderer):
        threads.append(get_ident())
        calls.append(('validate', model))
        return validated(model, renderer)
    def saver(root, model, renderer, *, expected):
        threads.append(get_ident())
        calls.append(('save', expected))
        return snapshot(root, model)
    owner = make_owner(reader=reader, discover=discover, importer=importer,
                       validator=validator, saver=saver)
    assert not owner.busy and not owner.timer.isActive() and not threads
    assert not list(tmp_path.iterdir())
    owner.event.connect(events.append)
    requests = [('load', {}), ('recover', {}), ('discover', {'source': str(tmp_path / 'source')}),
                ('import', {'source': str(tmp_path / 'source'), 'candidate': 'model/one.model3.json'}),
                ('validate', {'model_path': str(tmp_path / 'one.model3.json'), 'renderer': {'backend': 'legacy'}}),
                ('save', {'model_path': str(tmp_path / 'one.model3.json'), 'renderer': {'backend': 'legacy'},
                          'expected': 'a' * 64})]
    for operation, payload in requests:
        request_id = owner.submit(operation, **payload)
        wait(owner)
        assert events[-1]['request_id'] == request_id and events[-1]['status'] == 'ok'
    assert len(calls) == 6 and calls[:2] == [('read', False), ('read', True)]
    assert all(thread != get_ident() for thread in threads)
    assert owner.shutdown(2) and not any(thread.is_alive() for thread in owner._executor._threads)


def test_request_identity_precedes_even_executor_failure(make_owner):
    class BrokenExecutor:
        def submit(self, *args, **kwargs):
            raise RuntimeError('private provider or user path')
    events = []
    owner = make_owner(executor=BrokenExecutor())
    owner.event.connect(events.append)
    request = owner.submit('load')
    assert events == []
    owner.tick()
    assert events == [{'request_id': request, 'operation': 'load', 'status': 'failed',
                       'value': None, 'code': 'FAILED'}]


def test_executor_never_owns_native_runtime_wrapper(make_owner):
    class ControlledExecutor:
        def submit(self, function, *args):
            self.function, self.args = function, args
            self.future = Future()
            return self.future
    executor = ControlledExecutor()
    owner = make_owner(executor=executor)
    owner.submit('load')
    assert executor.function is _run_operation
    assert not any(item is owner for item in executor.args)
    executor.future.set_result(executor.function(*executor.args))
    wait(owner)


def test_cancelled_discovery_retains_owner_and_masks_ignored_cancellation(make_owner, tmp_path):
    entered, release = Event(), Event()
    tokens, events = [], []
    def discover(source, *, cancelled):
        tokens.append(cancelled)
        entered.set()
        assert release.wait(2)
        return discovered(source)
    owner = make_owner(discover=discover)
    owner.event.connect(events.append)
    request = owner.submit('discover', source=tmp_path / 'source')
    assert entered.wait(1)
    try:
        assert owner.cancel() and tokens[0].is_set()
        assert owner.busy and owner.work_pending and owner in retained_avatar_runtimes()
        with pytest.raises(AvatarSettingsRuntimeError, match='owns its worker'):
            owner.submit('load')
        assert events == [{'request_id': request, 'operation': 'discover', 'status': 'cancelled',
                           'value': None, 'code': 'CANCELLED'}]
    finally:
        release.set()
    wait(owner)
    assert len(events) == 1 and owner not in retained_avatar_runtimes()
    owner.submit('load')
    wait(owner)
    assert events[-1]['operation'] == 'load' and events[-1]['status'] == 'ok'


def test_cancelled_completed_import_stays_inert_and_result_is_fenced(make_owner, tmp_path):
    completed = Event()
    def importer(root, source, candidate, **kwargs):
        result = imported(root)
        completed.set()
        return result
    owner = make_owner(importer=importer)
    events = []
    owner.event.connect(events.append)
    owner.submit('import', source=tmp_path / 'source', candidate='one.model3.json')
    assert completed.wait(1)
    assert owner.cancel()
    wait(owner)
    assert len(events) == 1 and events[0]['status'] == 'cancelled'


def test_timeout_preview_never_publishes_late_value(make_owner, tmp_path):
    entered, release, events = Event(), Event(), []
    clock = [0.]
    def discover(source, **kwargs):
        entered.set()
        assert release.wait(2)
        return discovered(source)
    owner = make_owner(discover=discover, timeout=.1, clock=lambda: clock[0])
    owner.event.connect(events.append)
    owner.submit('discover', source=tmp_path / 'source')
    assert entered.wait(1)
    try:
        clock[0] = 1.
        owner.tick()
        assert owner.busy and events[0]['status'] == 'timeout'
        owner.tick()
        assert len(events) == 1
    finally:
        release.set()
    wait(owner)
    assert len(events) == 1


def test_completed_preview_over_deadline_reports_timeout_without_value(make_owner, tmp_path):
    clock = [0.]
    def discover(source, **kwargs):
        clock[0] = 1.
        return discovered(source)
    owner = make_owner(discover=discover, timeout=.1, clock=lambda: clock[0])
    events = []
    owner.event.connect(events.append)
    owner.submit('discover', source=tmp_path / 'source')
    wait(owner)
    assert len(events) == 1 and events[0]['status'] == 'timeout' and events[0]['value'] is None


def test_timed_out_save_finishes_once_after_close_without_replay(make_owner, tmp_path):
    entered, release, events, calls = Event(), Event(), [], []
    clock = [0.]
    def saver(root, model, renderer, **kwargs):
        calls.append((model, renderer, kwargs['expected']))
        entered.set()
        assert release.wait(2)
        return snapshot(root, model)
    owner = make_owner(saver=saver, timeout=.1, clock=lambda: clock[0])
    owner.event.connect(events.append)
    request = owner.submit('save', model_path=tmp_path / 'one.model3.json',
                           renderer={'backend': 'legacy'}, expected='a' * 64)
    assert entered.wait(1)
    try:
        clock[0] = 1.
        owner.tick()
        assert owner.pending_save == request and events[0]['status'] == 'timeout'
        assert not owner.cancel()
        assert not owner.shutdown(0) and owner.closed and owner.busy
        assert owner.pending_save == request and owner in retained_avatar_runtimes()
    finally:
        release.set()
    wait(owner)
    assert len(calls) == 1 and [event['status'] for event in events] == ['timeout', 'ok']
    assert events[1]['request_id'] == request and events[1]['value']['avatar_path'].endswith('one.model3.json')
    assert owner.pending_save is None and owner not in retained_avatar_runtimes()
    owner.tick()
    assert len(events) == 2


def test_cancel_save_is_ignored_and_closed_parent_does_not_destroy_pending_runtime(make_owner, tmp_path):
    entered, release, events = Event(), Event(), []
    parent = QWidget()
    def saver(root, model, renderer, **kwargs):
        entered.set()
        assert release.wait(2)
        return snapshot(root, model)
    owner = make_owner(parent=parent, saver=saver)
    owner.event.connect(events.append)
    owner.submit('save', model_path=tmp_path / 'one.model3.json', renderer={'backend': 'legacy'}, expected='a' * 64)
    assert entered.wait(1)
    try:
        assert owner.parent() is None and not owner.cancel()
        assert not owner.close()
        parent.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        owner.tick()
        assert owner.busy and events == []
    finally:
        release.set()
    wait(owner)
    assert len(events) == 1 and events[0]['status'] == 'ok'


def test_timed_out_save_conflict_is_reconciled_without_second_write(make_owner, tmp_path):
    entered, release, events, calls = Event(), Event(), [], []
    clock = [0.]
    class Conflict(ValueError):
        code = 'CONFLICT'
    def saver(*args, **kwargs):
        calls.append(1)
        entered.set()
        assert release.wait(2)
        raise Conflict('Do not expose existing model paths or data.')
    owner = make_owner(saver=saver, timeout=.1, clock=lambda: clock[0])
    owner.event.connect(events.append)
    owner.submit('save', model_path=tmp_path / 'one.model3.json', renderer={'backend': 'legacy'}, expected='a' * 64)
    assert entered.wait(1)
    try:
        clock[0] = 1.
        owner.tick()
    finally:
        release.set()
    wait(owner)
    assert calls == [1] and [event['status'] for event in events] == ['timeout', 'failed']
    assert events[-1]['code'] == 'CONFLICT' and events[-1]['value'] is None


def test_reentrant_saved_event_can_start_new_read_after_actual_owner_retirement(make_owner, tmp_path):
    owner = make_owner()
    events = []
    def receive(event):
        events.append(event)
        if event['operation'] == 'save':
            assert owner.pending_save is None
            owner.submit('load')
    owner.event.connect(receive)
    owner.submit('save', model_path=tmp_path / 'one.model3.json', renderer={'backend': 'legacy'}, expected='a' * 64)
    wait(owner)
    assert [event['operation'] for event in events] == ['save', 'load']


def test_import_cleanup_owners_block_work_and_recover_off_qt_before_read(make_owner, tmp_path):
    class Ownership:
        def __init__(self):
            self.clean = False
            self.calls = []
        def retry_cleanup(self):
            self.calls.append(get_ident())
            return self.clean
    class CleanupError(ValueError):
        code = 'cleanup'
        def __init__(self, owner):
            self.retained_owners = (owner,)
            super().__init__('private unknown file')
    held, reads, events = Ownership(), [], []
    def importer(*args, **kwargs):
        raise CleanupError(held)
    def reader(root, **kwargs):
        reads.append((get_ident(), kwargs['explicit_recovery']))
        return snapshot(root)
    owner = make_owner(importer=importer, reader=reader)
    owner.event.connect(events.append)
    owner.submit('import', source=tmp_path / 'source', candidate='one.model3.json')
    wait(owner, lambda runtime: runtime._active is None)
    assert owner.busy and not owner.work_pending and owner.retained_owners == (held,)
    with pytest.raises(AvatarSettingsRuntimeError):
        owner.submit('load')
    owner.submit('recover')
    assert owner.work_pending
    wait(owner, lambda runtime: runtime._active is None)
    assert reads == [] and events[-1]['code'] == 'CLEANUP' and not owner.work_pending
    held.clean = True
    owner.submit('recover')
    wait(owner)
    assert owner.retained_owners == () and not owner.work_pending and len(reads) == 1 and reads[0][1] is True
    assert all(thread != get_ident() for thread in held.calls) and reads[0][0] != get_ident()


@pytest.mark.skipif(os.name != 'nt', reason='Windows DPAPI and deletion handles')
def test_explicit_recovery_cleans_dead_import_off_qt_and_load_leaves_it(make_owner, tmp_path, monkeypatch):
    store = tmp_path / 'avatar-imports'
    store.mkdir()
    directory = store / ('a' * 32)
    register = """
import os
from pathlib import Path
import sys
from amika.avatar.import_recovery import ImportJournal

directory = Path(sys.argv[1])
journal = ImportJournal(directory.parent, directory, 'content/Witch.model3.json')
directory.mkdir()
journal.claim_directory('')
os._exit(23)
"""
    result = subprocess.run(
        [sys.executable, '-B', '-c', register, str(directory)],
        env={**os.environ, 'PYTHONPATH': str(Path(import_recovery.__file__).resolve().parents[2])},
        capture_output=True, text=True, timeout=20, check=False,
    )
    assert result.returncode == 23, result.stderr
    marker, = store.glob('*.import-owner')
    calls, events = [], []
    original = import_recovery.recover_imports

    def recover(root, *, cancelled):
        calls.append(get_ident())
        return original(root, cancelled=cancelled)

    monkeypatch.setattr(import_recovery, 'recover_imports', recover)
    owner = make_owner(reader=None)
    owner.event.connect(events.append)
    owner.submit('load')
    wait(owner)
    assert events[-1]['status'] == 'ok'
    assert marker.is_file() and directory.is_dir() and not calls
    initial = events[-1]['value']

    owner.submit('recover')
    wait(owner)
    assert events[-1]['status'] == 'ok' and events[-1]['value'] == initial
    assert len(calls) == 1 and calls[0] != get_ident()
    assert not marker.exists() and not directory.exists()


def test_shutdown_retries_owned_cleanup_once_and_retains_unfamiliar_bytes(make_owner, tmp_path):
    class Ownership:
        clean = False
        calls = 0
        def retry_cleanup(self):
            self.calls += 1
            return self.clean
    class Failure(ValueError):
        code = 'cleanup'
        def __init__(self, owner):
            self.owner = owner
    held = Ownership()
    def importer(*args, **kwargs):
        raise Failure(held)
    owner = make_owner(importer=importer)
    owner.submit('import', source=tmp_path / 'source', candidate='one.model3.json')
    wait(owner, lambda runtime: runtime._active is None)
    assert not owner.shutdown(.1) and held.calls == 1
    assert owner.retained_owners == (held,) and owner in retained_avatar_runtimes()
    held.clean = True
    assert owner.shutdown(2) and held.calls == 2


@pytest.mark.parametrize('operation,payload', [
    ('load', {'unexpected': True}), ('unknown', {}),
    ('discover', {'source': 'relative'}),
    ('import', {'source': 'relative', 'candidate': 'one.model3.json'}),
    ('import', {'source': str(Path.cwd()), 'candidate': '../one.model3.json'}),
    ('import', {'source': str(Path.cwd()), 'candidate': 'C:/one.model3.json'}),
    ('import', {'source': str(Path.cwd()), 'candidate': 'nested\\one.model3.json'}),
    ('save', {'model_path': str(Path.cwd() / 'one.model3.json'), 'renderer': {'backend': 'legacy'}}),
    ('save', {'model_path': str(Path.cwd() / 'one.model3.json'), 'renderer': {'backend': 'legacy'},
              'expected': None}),
    ('validate', {'model_path': str(Path.cwd() / 'one.model3.json'), 'renderer': {'backend': 'invented'}}),
])
def test_lexical_invalid_commands_never_start_workers(make_owner, operation, payload):
    owner = make_owner()
    with pytest.raises(AvatarSettingsRuntimeError):
        owner.submit(operation, **payload)
    assert owner._executor is None and not owner.busy


@pytest.mark.parametrize('result', [None, {'secret': 'private'},
    {'source': 'relative', 'kind': 'folder', 'candidates': ['one.model3.json']},
    {'source': str(Path.cwd()), 'kind': 'folder', 'candidates': ['../one.model3.json']},
    {'source': str(Path.cwd()), 'kind': 'folder', 'candidates': []},
    {'source': str(Path.cwd()), 'kind': 'folder', 'candidates': ['one.model3.json', 'one.model3.json']},
    {'source': str(Path.cwd()), 'kind': 'folder', 'candidates': ['x' * (1024 * 1024) + '.model3.json']},
])
def test_bad_worker_dtos_are_fenced_without_private_failure_strings(make_owner, tmp_path, result):
    owner = make_owner(discover=lambda *args, **kwargs: result)
    events = []
    owner.event.connect(events.append)
    owner.submit('discover', source=tmp_path / 'source')
    wait(owner)
    assert len(events) == 1 and events[0]['status'] == 'failed'
    assert events[0]['code'] == 'PROTOCOL' and events[0]['value'] is None


def test_external_executor_lifetime_is_not_shutdown_by_controller(make_owner):
    executor = ThreadPoolExecutor(max_workers=1)
    try:
        owner = make_owner(executor=executor)
        owner.submit('load')
        wait(owner)
        assert owner.shutdown(1)
        assert executor.submit(lambda: 17).result(1) == 17
    finally:
        executor.shutdown(wait=True)


@pytest.mark.parametrize('operation', ['discover', 'import', 'save', 'validate'])
def test_worker_results_cannot_redirect_selected_sources_or_models(make_owner, tmp_path, operation):
    callbacks = {'discover': lambda *args, **kwargs: discovered(tmp_path / 'different-source'),
                 'importer': lambda *args, **kwargs: dict(imported(tmp_path), model_path=str(tmp_path / 'external.model3.json')),
                 'saver': lambda *args, **kwargs: snapshot(tmp_path, tmp_path / 'different.model3.json'),
                 'validator': lambda *args, **kwargs: validated(tmp_path / 'different.model3.json', {'backend': 'legacy'})}
    owner = make_owner(**callbacks)
    events = []
    owner.event.connect(events.append)
    payload = ({'source': tmp_path / 'source'} if operation == 'discover' else
               {'source': tmp_path / 'source', 'candidate': 'one.model3.json'} if operation == 'import' else
               {'model_path': tmp_path / 'one.model3.json', 'renderer': {'backend': 'legacy'}})
    if operation == 'save':
        payload['expected'] = 'a' * 64
    owner.submit(operation, **payload)
    wait(owner)
    assert len(events) == 1 and events[0]['code'] == 'PROTOCOL' and events[0]['value'] is None


def test_import_count_includes_source_limit_plus_backup_and_receipt(make_owner, tmp_path):
    owner = make_owner(importer=lambda root, *args, **kwargs: dict(imported(root), file_count=4098))
    events = []
    owner.event.connect(events.append)
    owner.submit('import', source=tmp_path / 'source', candidate='one.model3.json')
    wait(owner)
    assert events[0]['status'] == 'ok' and events[0]['value']['file_count'] == 4098


def test_partial_managed_copy_cannot_validate_without_completed_receipt(make_owner, tmp_path, monkeypatch):
    from amika.avatar import import_store
    from amika.avatar.model import validate_model
    partial = tmp_path / 'avatar-imports' / ('d' * 32) / 'content'
    partial.mkdir(parents=True)
    model = partial / 'Witch.model3.json'
    (partial / 'one.moc3').write_bytes(b'deterministic metadata-only fixture')
    (partial / 'one.png').write_bytes(b'deterministic metadata-only fixture')
    model.write_text(json.dumps({'Version': 3, 'FileReferences': {
        'Moc': 'one.moc3', 'Textures': ['one.png']}}), encoding='utf-8')
    assert validate_model(model).path == model
    admitted_threads = []
    actual_admission = import_store.admit_imported_avatar
    def admission(root, selected):
        admitted_threads.append(get_ident())
        return actual_admission(root, selected)
    monkeypatch.setattr(import_store, 'admit_imported_avatar', admission)
    owner = make_owner(validator=None)
    events = []
    owner.event.connect(events.append)
    owner.submit('validate', model_path=model, renderer={'backend': 'legacy'})
    wait(owner)
    assert len(events) == 1 and events[0]['status'] == 'failed' and events[0]['value'] is None
    assert events[0]['code'] in ('INVALID_MODEL', 'STORAGE')
    assert admitted_threads and all(thread != get_ident() for thread in admitted_threads)
    assert model.exists() and not (partial.parent / 'receipt.json').exists()


def test_shutdown_budget_uses_real_clock_even_with_frozen_fixture_clock(make_owner, tmp_path):
    entered, release = Event(), Event()
    def saver(root, model, renderer, **kwargs):
        entered.set()
        assert release.wait(2)
        return snapshot(root, model)
    owner = make_owner(saver=saver, clock=lambda: 0.)
    owner.submit('save', model_path=tmp_path / 'one.model3.json', renderer={'backend': 'legacy'}, expected='a' * 64)
    assert entered.wait(1)
    try:
        started = time.monotonic()
        assert not owner.shutdown(.02)
        assert time.monotonic() - started < .25
    finally:
        release.set()
    wait(owner)
