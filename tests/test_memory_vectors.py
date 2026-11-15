"""Bounded normalized float32 publication and corrupt-index forgetting."""

import math
import struct

import pytest

from amika.memory.store import _normalize, digest
from test_memory_store import opened, archive, assert_code


def row(identity='event:event_one:0', parent='event:event_one', vector=None):
    return {'id': identity, 'parentId': parent, 'hash': digest('Original fixture text'),
            'vector': [3, 4, 0] if vector is None else vector}


def metadata():
    return {'model': 'fixture-bge', 'dimensions': 3, 'embeddingRevision': 'fixture-r1',
            'providerFingerprint': digest('fixture-provider')}


def test_vectors_use_normalized_row_major_little_endian_float32(tmp_path):
    store = opened(tmp_path)
    archive(store)
    marker = store.write_vectors([row()], metadata(), expected_generation=store.state['generation'])
    payload = (store.root / marker['file']).read_bytes()
    assert len(payload) == 12 and struct.unpack('<fff', payload) == pytest.approx((.6, .8, 0))
    assert marker['sha256'] == digest(payload) and marker['items'] == [{key: value for key, value in row().items() if key != 'vector'}]
    assert store.read_vectors(marker)[0]['vector'] == pytest.approx([.6, .8, 0])
    assert store.state['vectors']['embeddingRevision'] == 'fixture-r1'


@pytest.mark.parametrize('vector', [[0, 0, 0], [math.nan, 0, 0], [math.inf, 0, 0], [True, 0, 0], [1, 0], 'not a vector'])
def test_invalid_vectors_do_not_publish_metadata_or_files(tmp_path, vector):
    store = opened(tmp_path)
    assert_code('INVALID_EMBEDDING', lambda: store.write_vectors([row(vector=vector)], metadata(), expected_generation=store.state['generation']))
    assert store.state['vectors'] is None and not tuple(store.root.glob('vectors-*.f32'))


def test_large_finite_vectors_normalize_without_overflow():
    assert _normalize([1e308, 1e308], 2) == pytest.approx([2**-.5, 2**-.5])


def test_vector_hash_length_and_path_admission(tmp_path):
    store = opened(tmp_path)
    marker = store.write_vectors([row()], metadata(), expected_generation=store.state['generation'])
    assert_code('MEMORY_CORRUPT', lambda: store.read_vectors({**marker, 'file': '../outside.f32'}))
    assert_code('MEMORY_CORRUPT', lambda: store.read_vectors({**marker, 'dimensions': None}))
    assert_code('MEMORY_CORRUPT', lambda: store.read_vectors({**marker, 'items': [{'id': None, 'parentId': 'event:one', 'hash': 'x'}]}))
    vector = store.root / marker['file']
    vector.write_bytes(b'bad byte count')
    assert_code('MEMORY_CORRUPT', lambda: store.read_vectors(marker))


def test_forgetting_preserves_unrelated_vectors_and_removes_deleted_parents(tmp_path):
    store = opened(tmp_path)
    archive(store)
    archive(store, 'event_two', user='My hobby is swimming.')
    previous = store.write_vectors([row(), row('event:event_two:0', 'event:event_two', [0, 0, 1])], metadata(),
                                   expected_generation=store.state['generation'])
    unrelated = store.root / 'unrelated-private.txt'
    unrelated.write_bytes(b'Unrelated owned user file')
    store.forget('event_one', expected_revision=store.state['revision'])
    current = store.state['vectors']
    assert current['embeddingRevision'] == previous['embeddingRevision']
    assert [item['parentId'] for item in store.read_vectors(current)] == ['event:event_two']
    assert not (store.root / previous['file']).exists()
    assert unrelated.read_bytes() == b'Unrelated owned user file'


@pytest.mark.parametrize('damage', ['bytes', 'marker'])
def test_corrupt_rebuildable_vectors_never_prevent_forgetting(tmp_path, damage):
    store = opened(tmp_path)
    archive(store)
    marker = store.write_vectors([row()], metadata(), expected_generation=store.state['generation'])
    if damage == 'bytes':
        (store.root / marker['file']).write_bytes(b'corrupt vectors')
    else:
        store.transact(lambda state: state.update(vectors={'file': None, 'dimensions': None}))
    store.forget('event_one', expected_revision=store.state['revision'])
    assert store.state['vectors'] is None and store.state['eventIds'] == []
    assert not (store.events_dir / 'event_one.json').exists()


def test_stale_vector_publication_after_forgetting_is_rejected(tmp_path):
    store = opened(tmp_path)
    generation = store.state['generation']
    store.forget(expected_revision=store.state['revision'], clear=True)
    assert_code('MEMORY_STALE', lambda: store.write_vectors([row()], metadata(), expected_generation=generation))
    assert store.state['vectors'] is None


def test_actual_generated_hash_chunk_ids_publish_and_keep_parent_identity(tmp_path):
    from amika.memory.retrieval import documents, embedding_documents
    store = opened(tmp_path)
    original = archive(store)
    chunks = embedding_documents(documents(store.state, [original]))
    assert chunks[0]['id'] == 'event:event_one#0' and chunks[0]['parentId'] == 'event:event_one'
    marker = store.write_vectors([{**chunk, 'vector': [1, 0, 0]} for chunk in chunks], metadata(),
                                expected_generation=store.state['generation'])
    assert store.read_vectors(marker)[0]['id'] == chunks[0]['id']
    assert_code('INVALID_EMBEDDING', lambda: store.write_vectors([row('event:event_one#word')], metadata(),
               expected_generation=store.state['generation']))
    assert_code('INVALID_EMBEDDING', lambda: store.write_vectors([row(parent='event:event_one#0')], metadata(),
               expected_generation=store.state['generation']))
