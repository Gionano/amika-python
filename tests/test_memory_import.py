"""Explicit selected legacy import, exact backup and no remigration."""

import json

import pytest

from amika.memory.store import digest
from test_memory_store import opened, archive, assert_code


def legacy_bytes():
    return json.dumps({'lastSeen': 1200, 'profile': {'userName': 'Budi😀', 'nickname': 'dear',
        'facts': [{'text': 'A legacy preference', 'category': 'preference', 'createdAt': '2020-01-01T00:00:00Z'}]},
        'episodes': [{'summary': 'A legacy episode', 'topic': 'Unverified memory', 'date': '2020-01-01'}]},
        ensure_ascii=False, indent=3).encode('utf-8') + b'\n'


def test_explicit_import_keeps_source_bytes_and_unverified_provenance(tmp_path):
    source = tmp_path / 'selected-memory.json'
    data = legacy_bytes()
    source.write_bytes(data)
    store = opened(tmp_path / 'target')
    result = store.import_legacy(source, expected_revision=store.state['revision'])
    assert result['legacyHash'] == digest(data)
    assert store.backup_path.read_bytes() == source.read_bytes() == data
    assert store.state['profile']['userName'] == 'Budi😀'
    assert all(row['origin'] == row['status'] == 'legacy' and not row['quotes'] and not row['sourceIds'] for row in store.state['facts'])
    assert store.state['episodes'][0]['status'] == 'legacy' and store.state['jobs'] == []
    store.forget(expected_revision=store.state['revision'], clear=True)
    assert not store.backup_path.exists() and source.read_bytes() == data
    assert store.state['profile'] == {'userName': '', 'nickname': 'sayang', 'legacy': False}
    assert_code('IMPORT_NOT_EMPTY', lambda: store.import_legacy(source, expected_revision=store.state['revision']))


@pytest.mark.parametrize('data', [b'{corrupt', b'{"profile":{},"profile":{}}', b'[]', b'{"profile":{"facts":[42]}}', b'{"episodes":[{}]}'])
def test_invalid_explicit_import_preserves_current_state_and_has_no_backup(tmp_path, data):
    source = tmp_path / 'selected-memory.json'
    source.write_bytes(data)
    store = opened(tmp_path / 'target')
    state = store.state_path.read_bytes()
    assert_code('LEGACY_MEMORY_CORRUPT', lambda: store.import_legacy(source, expected_revision=store.state['revision']))
    assert store.state_path.read_bytes() == state and not store.backup_path.exists()
    assert source.read_bytes() == data


def test_import_requires_empty_target_and_current_revision(tmp_path):
    source = tmp_path / 'selected-memory.json'
    source.write_bytes(legacy_bytes())
    store = opened(tmp_path / 'target')
    assert_code('CONFLICT', lambda: store.import_legacy(source, expected_revision=store.state['revision'] - 1))
    archive(store)
    assert_code('IMPORT_NOT_EMPTY', lambda: store.import_legacy(source, expected_revision=store.state['revision']))
    assert not store.backup_path.exists()


def test_changed_owned_legacy_backup_is_preserved_after_forget_commit(tmp_path):
    source = tmp_path / 'selected-memory.json'
    source.write_bytes(legacy_bytes())
    store = opened(tmp_path / 'target')
    store.import_legacy(source, expected_revision=store.state['revision'])
    store.backup_path.write_bytes(b'Unrelated replacement backup')
    assert_code('LEGACY_MEMORY_CHANGED', lambda: store.forget(expected_revision=store.state['revision'], clear=True))
    assert store.state['facts'] == [] and store.state['purgeLegacy']
    assert store.backup_path.read_bytes() == b'Unrelated replacement backup'
    assert source.read_bytes() == legacy_bytes()
