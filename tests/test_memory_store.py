"""Native version 2 original durability, ownership and forgetting fixtures."""

import os
import json
import multiprocessing
import subprocess
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest

from amika.memory.store import MemoryStore, _tree, _lease, _json_bytes, _plain
from amika.memory.errors import MemoryError
from amika.core.paths import AppPaths


def event(identity='event_one', *, user='My favorite character is Hikari.', assistant='I will remember that.', timestamp=1000):
    return {'id': identity, 'sessionId': 'session_one', 'turnId': 'turn:one', 'speechId': 'turn:one:speech',
        'timestamp': timestamp, 'origin': 'conversation', 'userText': user, 'assistantText': assistant}


def opened(tmp_path):
    store = MemoryStore(tmp_path, now=lambda: 1000)
    store.open()
    return store


def archive(store, identity='event_one', **values):
    return store.archive(event(identity, **values), expected_generation=store.state['generation'])


def assert_code(code, operation):
    with pytest.raises(MemoryError) as caught:
        operation()
    assert caught.value.code == code


def test_native_temporary_handle_closes_before_rename(tmp_path):
    temporary, target = tmp_path / 'temporary', tmp_path / 'target'
    with _plain(temporary, create=True) as (stream, _):
        stream.write(b'fixture')
    os.replace(temporary, target)
    assert target.read_bytes() == b'fixture'


def test_native_directory_and_writer_ownership(tmp_path):
    store = MemoryStore(tmp_path)
    assert store.data_dir == tmp_path
    with _tree(store.events_dir, create=True):
        with _lease(store.root / 'state.json.lock'):
            state = store._load()
            store._write(store.state_path, _json_bytes(state, 1024 * 1024))
    assert store.state_path.is_file()
    assert not (store.root / 'state.json.lock').exists()


def test_constructor_accepts_path_and_app_paths_without_filesystem_io(tmp_path, monkeypatch):
    target = tmp_path / 'not-created'
    paths = AppPaths(target)
    def unexpected(*args, **kwargs):
        raise AssertionError('Constructor inspected the filesystem')
    monkeypatch.setattr(type(tmp_path), 'mkdir', unexpected)
    monkeypatch.setattr(type(tmp_path), 'stat', unexpected)
    assert MemoryStore(target).data_dir == target
    assert MemoryStore(paths).data_dir == target


def test_open_never_inspects_unselected_legacy_file(tmp_path):
    legacy = tmp_path / 'memory.json'
    legacy.write_bytes(b'private corrupt legacy bytes')
    store = opened(tmp_path)
    assert store.state['facts'] == [] and store.state['migrationComplete']
    assert store.state['legacyHash'] is None and legacy.read_bytes() == b'private corrupt legacy bytes'
    assert not store.backup_path.exists()


def test_archive_is_immutable_idempotent_and_publishes_jobs_after_original(tmp_path):
    store = opened(tmp_path)
    row = archive(store)
    original = (store.events_dir / 'event_one.json').read_bytes()
    assert row['sequence'] == 1
    assert [job['type'] for job in store.state['jobs']] == ['extract', 'embed']
    assert [job['dueAt'] for job in store.state['jobs']] == [121000, 1000]
    assert archive(store) == row
    assert store.state['eventIds'] == ['event_one'] and len(store.state['jobs']) == 2
    assert_code('DUPLICATE_MEMORY_EVENT', lambda: archive(store, assistant='A conflicting original.'))
    assert (store.events_dir / 'event_one.json').read_bytes() == original


def test_event_and_state_copies_cannot_mutate_persisted_data(tmp_path):
    store = opened(tmp_path)
    archive(store)
    state, original = store.snapshot(), store.event('event_one')
    state['eventIds'].clear()
    original['userText'] = 'Unpublished changed user'
    assert store.snapshot()['eventIds'] == ['event_one']
    assert store.event('event_one')['userText'] == event()['userText']


def test_failed_mutation_does_not_overwrite_state(tmp_path):
    store = opened(tmp_path)
    before = store.state_path.read_bytes()
    def fail(state):
        state['profile']['userName'] = 'A half-published private value'
        raise MemoryError('INVALID_EVIDENCE', 400)
    assert_code('INVALID_EVIDENCE', lambda: store.transact(fail))
    assert store.state_path.read_bytes() == before
    assert_code('MEMORY_CORRUPT', lambda: store.transact(lambda state: state.update(revision=1.5)))
    assert store.state_path.read_bytes() == before


def test_failed_state_publication_recovers_complete_orphan_once(tmp_path, monkeypatch):
    store = opened(tmp_path)
    before = store.state_path.read_bytes()
    original_write = store._write
    def fail_state(path, data, **options):
        if path == store.state_path:
            raise MemoryError('MEMORY_STORAGE')
        return original_write(path, data, **options)
    monkeypatch.setattr(store, '_write', fail_state)
    assert_code('MEMORY_STORAGE', lambda: archive(store))
    assert store.state_path.read_bytes() == before
    assert (store.events_dir / 'event_one.json').is_file()
    replacement = opened(tmp_path)
    assert replacement.state['eventIds'] == ['event_one'] and len(replacement.state['jobs']) == 2
    replacement.open()
    assert len(replacement.state['jobs']) == 2


def test_corrupt_state_and_originals_are_preserved(tmp_path):
    store = opened(tmp_path)
    store.state_path.write_bytes(b'{corrupt-private-state')
    assert_code('MEMORY_CORRUPT', lambda: MemoryStore(tmp_path).open())
    assert store.state_path.read_bytes() == b'{corrupt-private-state'
    other = opened(tmp_path / 'other')
    archive(other)
    original = other.events_dir / 'event_one.json'
    original.write_bytes(b'{corrupt-private-original')
    assert_code('MEMORY_CORRUPT', lambda: MemoryStore(tmp_path / 'other').open())
    assert original.read_bytes() == b'{corrupt-private-original'


def test_forget_cascades_supported_records_and_fences_old_work(tmp_path):
    store = opened(tmp_path)
    archive(store)
    archive(store, 'event_two', user='My unrelated hobby is swimming.')
    def records(state):
        state['facts'] = [{'id': 'fact_one', 'sourceIds': ['event_one'], 'subject': 'user', 'predicate': 'name',
            'value': 'Hikari', 'status': 'active', 'origin': 'extracted'},
            {'id': 'fact_two', 'sourceIds': ['event_two'], 'subject': 'user', 'predicate': 'hobby',
             'value': 'swimming', 'status': 'active', 'origin': 'extracted'}]
        state['episodes'] = [{'id': 'episode_one', 'sourceIds': ['event_one']},
                             {'id': 'episode_two', 'sourceIds': ['event_two']}]
    store.transact(records)
    before = store.state
    impact = store.preview_delete('fact_one', kind='fact')
    assert impact['eventIds'] == ['event_one'] and impact['factCount'] == 1 and impact['episodeCount'] == 1
    assert_code('CONFLICT', lambda: store.forget('fact_one', expected_revision=before['revision'] - 1, kind='fact'))
    result = store.forget('fact_one', expected_revision=before['revision'], kind='fact')
    assert result['generation'] != before['generation'] and result['revision'] == before['revision'] + 1
    assert store.state['eventIds'] == ['event_two'] and store.state['tombstones'] == ['event_one']
    assert not (store.events_dir / 'event_one.json').exists()
    assert [row['id'] for row in store.state['facts']] == ['fact_two']
    assert [row['id'] for row in store.state['episodes']] == ['episode_two']
    assert all(job['sourceIds'] == ['event_two'] and job['generation'] == result['generation'] for job in store.state['jobs'])
    assert_code('MEMORY_STALE', lambda: store.archive(event('event_three'), expected_generation=before['generation']))
    assert_code('MEMORY_STALE', lambda: archive(store))


def test_tombstone_is_durable_before_failed_physical_cleanup(tmp_path, monkeypatch):
    from amika.memory import store as module
    store = opened(tmp_path)
    archive(store)
    delete = module._delete
    def blocked(path, **values):
        if path.name == 'event_one.json':
            raise MemoryError('MEMORY_STORAGE')
        return delete(path, **values)
    monkeypatch.setattr(module, '_delete', blocked)
    assert_code('MEMORY_STORAGE', lambda: store.forget('event_one', expected_revision=store.state['revision']))
    assert store.state['eventIds'] == [] and store.state['tombstones'] == ['event_one']
    assert (store.events_dir / 'event_one.json').is_file()
    monkeypatch.setattr(module, '_delete', delete)
    replacement = opened(tmp_path)
    assert replacement.state['eventIds'] == [] and replacement.event('event_one') is None


def test_worker_lease_is_exclusive_but_does_not_block_other_thread_transactions(tmp_path):
    store = opened(tmp_path)
    with store.worker_lease():
        with pytest.raises(MemoryError) as caught:
            with MemoryStore(tmp_path).worker_lease():
                raise AssertionError('Second worker was admitted')
        assert caught.value.code == 'LOCK_BUSY'
        with ThreadPoolExecutor(max_workers=1) as pool:
            assert pool.submit(archive, store).result(timeout=3)['id'] == 'event_one'
    with MemoryStore(tmp_path).worker_lease():
        pass
    assert not (store.root / 'worker.lock').exists()


def test_explicit_lock_recovery_preserves_live_and_unknown_owners(tmp_path, monkeypatch):
    from amika.memory import store as module
    store = opened(tmp_path)
    lock = store.root / 'worker.lock'
    lock.write_bytes(b'unknown-owner')
    assert_code('LOCK_UNKNOWN', store.recover_worker_lock)
    assert lock.read_bytes() == b'unknown-owner'
    owner = json.dumps({'format': 1, 'pid': os.getpid(), 'token': 'a' * 32}).encode()
    lock.write_bytes(owner)
    assert_code('LOCK_BUSY', store.recover_worker_lock)
    assert lock.read_bytes() == owner
    monkeypatch.setattr(module, '_process_is_dead', lambda _: True)
    assert store.recover_worker_lock() and not lock.exists()


def test_hardlinked_original_is_rejected_without_modifying_either_path(tmp_path):
    store = opened(tmp_path)
    archive(store)
    original, alias = store.events_dir / 'event_one.json', tmp_path / 'alias.json'
    data = original.read_bytes()
    os.link(original, alias)
    assert_code('MEMORY_CORRUPT', lambda: store.event('event_one'))
    assert original.read_bytes() == alias.read_bytes() == data


@pytest.mark.parametrize('identity', ['../escape', 'name.json', 'name:stream', '', 'a' * 129])
def test_event_filename_admission_rejects_escape_and_alternate_streams(tmp_path, identity):
    store = opened(tmp_path)
    assert_code('INVALID_MEMORY', lambda: store.archive(event(identity), expected_generation=store.state['generation']))
    assert store.state['eventIds'] == []


def test_utf16_event_bound_matches_non_bmp_reference_lengths(tmp_path):
    store = opened(tmp_path)
    archive(store, user='😀' * 32768)
    assert_code('INVALID_MEMORY', lambda: archive(store, 'event_two', user='😀' * 32768 + 'x'))
    assert store.state['eventIds'] == ['event_one']


def _crash_transaction(directory, phase):
    from amika.memory.store import MemoryStore, _plain
    store = MemoryStore(directory)
    store.refresh()
    def interrupt(data):
        if phase == 'journal':
            os._exit(37)
        with _plain(store.state_path, write=True) as (stream, _):
            stream.seek(0)
            stream.truncate(0)
            stream.write(data[:len(data) // 2])
            stream.flush()
            os.fsync(stream.fileno())
            os._exit(38)
    store._write_state_bytes = interrupt
    store.transact(lambda state: state['profile'].update(userName='An uncommitted private value'))


@pytest.mark.parametrize('phase', ['journal', 'partial'])
def test_actual_child_death_recovers_owned_journal_without_partial_state(tmp_path, phase):
    store = opened(tmp_path)
    archive(store)
    before = store.state_path.read_bytes()
    child = multiprocessing.get_context('spawn').Process(target=_crash_transaction, args=(str(tmp_path), phase))
    child.start()
    try:
        child.join(10)
        assert not child.is_alive() and child.exitcode in (37, 38)
        assert store.journal_path.exists()
        replacement = MemoryStore(tmp_path)
        assert_code('LOCK_BUSY', replacement.open)
        assert replacement.recover_lock()
        replacement.open()
        # open's conservative orphan recovery publishes its own new revision,
        # while the uncommitted profile and original event remain unchanged.
        expected = json.loads(before)
        actual = replacement.state
        assert actual['profile'] == expected['profile'] and actual['eventIds'] == expected['eventIds']
        assert replacement.event('event_one')['userText'] == event()['userText']
        assert not replacement.journal_path.exists() and not replacement.commit_path.exists()
    finally:
        if child.is_alive():
            child.terminate()
            child.join(3)
        child.close()


def test_unknown_journal_preserves_existing_state_and_journal(tmp_path):
    store = opened(tmp_path)
    before = store.state_path.read_bytes()
    store.journal_path.write_bytes(b'unknown unsigned private journal')
    assert_code('MEMORY_CORRUPT', store.refresh)
    assert store.state_path.read_bytes() == before
    assert store.journal_path.read_bytes() == b'unknown unsigned private journal'


def test_held_native_reader_prevents_partial_state_update(tmp_path):
    store = opened(tmp_path)
    before = store.state_path.read_bytes()
    with _plain(store.state_path) as (reader, _):
        assert reader.read() == before
        assert_code('MEMORY_STORAGE', lambda: store.transact(lambda state: state['profile'].update(userName='Blocked private update')))
        reader.seek(0)
        assert reader.read() == before
    assert store.state_path.read_bytes() == before
    assert not store.journal_path.exists()
    store.transact(lambda state: state['profile'].update(userName='Committed name'))
    assert store.refresh()['profile']['userName'] == 'Committed name'


def test_replaced_first_state_prefix_is_not_owned_recovery_data(tmp_path, monkeypatch):
    store = MemoryStore(tmp_path)
    class Crash(BaseException):
        pass
    original = store._write_state_bytes
    def staged(data):
        original(data)
        raise Crash()
    monkeypatch.setattr(store, '_write_state_bytes', staged)
    with pytest.raises(Crash):
        store.open()
    body = store.state_path.read_bytes()
    retired = store.root / 'unrelated-retired.json'
    store.state_path.rename(retired)
    store.state_path.write_bytes(body[:len(body) // 2])
    assert_code('MEMORY_CORRUPT', store.refresh)
    assert store.state_path.read_bytes() == body[:len(body) // 2] and retired.read_bytes() == body


def test_replaced_tombstoned_original_survives_cleanup_retry(tmp_path, monkeypatch):
    from amika.memory import store as module
    store = opened(tmp_path)
    archive(store)
    original = store.events_dir / 'event_one.json'
    delete = module._delete
    def blocked(path, **values):
        if path == original:
            raise MemoryError('MEMORY_STORAGE')
        return delete(path, **values)
    monkeypatch.setattr(module, '_delete', blocked)
    assert_code('MEMORY_STORAGE', lambda: store.forget('event_one', expected_revision=store.state['revision']))
    monkeypatch.setattr(module, '_delete', delete)
    retired = tmp_path / 'unrelated-original.json'
    original.rename(retired)
    original.write_bytes(b'Unrelated replacement original')
    assert_code('MEMORY_CORRUPT', lambda: MemoryStore(tmp_path).open())
    assert original.read_bytes() == b'Unrelated replacement original'
    assert retired.is_file() and store.state['tombstones'] == ['event_one']


def _close_failure_api(monkeypatch, *, count=0, selected=None):
    from amika.memory import store as module
    api = module._api()
    state = SimpleNamespace(failures=count, selected=selected, paths={})
    def create(*values):
        handle = api.CreateFileW(*values)
        state.paths[handle] = values[0]
        return handle
    def close(handle):
        if state.failures and (state.selected is None or state.paths.get(handle) == state.selected):
            state.failures -= 1
            return 0
        return api.CloseHandle(handle)
    proxy = SimpleNamespace(CreateFileW=create, GetFileInformationByHandle=api.GetFileInformationByHandle,
        SetFileInformationByHandle=api.SetFileInformationByHandle, CloseHandle=close)
    monkeypatch.setattr(module, '_api', lambda: proxy)
    return state


def test_multiple_actual_failed_directory_closes_remain_reachable(tmp_path, monkeypatch):
    store = MemoryStore(tmp_path)
    _close_failure_api(monkeypatch, count=2)
    try:
        with pytest.raises(MemoryError) as caught:
            with store._guard():
                pass
        assert len(caught.value.retained_owners) == len(store.retained_owners) == 2
    finally:
        assert all(owner.close() for owner in store.retained_owners)


def test_selected_import_failed_close_preserves_actual_owner(tmp_path, monkeypatch):
    store = opened(tmp_path / 'target')
    selected = tmp_path / 'selected' / 'legacy.json'
    selected.parent.mkdir()
    selected.write_bytes(b'{}')
    state = _close_failure_api(monkeypatch, count=1, selected=str(selected.parent))
    try:
        with pytest.raises(MemoryError) as caught:
            store.import_legacy(selected, expected_revision=store.state['revision'])
        assert caught.value.code == 'LEGACY_MEMORY_CORRUPT'
        assert len(caught.value.retained_owners) == len(store.retained_owners) == 1
        assert selected.read_bytes() == b'{}'
    finally:
        state.failures = 0
        assert all(owner.close() for owner in store.retained_owners)


def test_directory_pins_deny_write_admission_and_replacement(tmp_path):
    import ctypes
    from amika.memory import store as module
    store = opened(tmp_path)
    with store._guard():
        api = module._api()
        handle = api.CreateFileW(str(store.root), 0x40000000, 7, None, 3, 0x02000000 | 0x00200000, None)
        assert handle is None or handle == ctypes.c_void_p(-1).value
        with pytest.raises(OSError):
            store.root.rename(tmp_path / 'replacement-directory')
    assert store.root.is_dir()


def test_junction_data_root_is_refused_without_touching_selected_target(tmp_path):
    target, junction = tmp_path / 'target', tmp_path / 'junction'
    target.mkdir()
    private = target / 'unrelated.txt'
    private.write_bytes(b'Unrelated selected target')
    result = subprocess.run(['cmd.exe', '/d', '/c', 'mklink', '/J', str(junction), str(target)],
                            capture_output=True, timeout=5)
    if result.returncode:
        pytest.skip('The controlled junction fixture is unavailable')
    try:
        assert_code('MEMORY_STORAGE', lambda: MemoryStore(junction).open())
        assert private.read_bytes() == b'Unrelated selected target'
        assert not (target / 'memory-v2').exists()
    finally:
        os.rmdir(junction)


def test_commit_only_initial_state_recovery_checks_original_identity(tmp_path, monkeypatch):
    from amika.memory import store as module
    store = MemoryStore(tmp_path)
    class Crash(BaseException):
        pass
    delete = module._delete
    def staged(path, **values):
        result = delete(path, **values)
        if path == store.journal_path:
            raise Crash()
        return result
    monkeypatch.setattr(module, '_delete', staged)
    with pytest.raises(Crash):
        store.open()
    monkeypatch.setattr(module, '_delete', delete)
    assert not store.journal_path.exists() and store.commit_path.exists()
    data = store.state_path.read_bytes()
    retired = store.root / 'unrelated-retired-state'
    store.state_path.rename(retired)
    store.state_path.write_bytes(data)
    assert_code('MEMORY_CORRUPT', store.refresh)
    assert store.state_path.read_bytes() == retired.read_bytes() == data


def test_uncommitted_unsigned_original_and_vector_files_are_preserved(tmp_path):
    store = opened(tmp_path)
    original = store.events_dir / 'unsigned_event.json'
    original.write_bytes(_json_bytes(event('unsigned_event'), 512 * 1024))
    vector = store.root / 'vectors-11111111-1111-1111-1111-111111111111.f32'
    vector.write_bytes(b'Unrelated uncommitted vectors')
    state = store.open()
    assert state['eventIds'] == []
    assert original.exists() and vector.read_bytes() == b'Unrelated uncommitted vectors'
