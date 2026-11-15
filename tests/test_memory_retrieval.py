"""Topic recall, correction chains and bounded complete evidence rendering."""

from copy import deepcopy
import hashlib
import json
import math

import pytest

from amika.memory.evidence import publish_fact, utf16_length, validate_fact
from amika.memory.errors import MemoryError
from amika.memory.retrieval import (
    bm25, documents, embedding_documents, fuse, normalized_vector, render_bundle, resolve_query, retrieve, tokens,
)
from test_memory_evidence import event, fact


def state():
    return {'version': 2, 'revision': 3, 'generation': 'memory-generation', 'facts': [], 'episodes': [], 'tombstones': []}


def packets(rendered):
    return [json.loads(line) for line in rendered.splitlines()[1:]]


def test_unicode_normalization_and_short_recall_anchor_use_substantial_user_speech():
    assert tokens('ＡＢＣ Hikari café １２３ aku') == ['abc', 'hikari', 'café', '123']
    history = [{'role': 'user', 'content': 'Aku memilih karakter Hikari untuk permainan baru.'},
               {'role': 'assistant', 'content': 'You told me your name is Budi.'}]
    assert resolve_query('ingat itu?', history).endswith(history[0]['content'])
    assert 'Budi' not in resolve_query('remember?', history)
    assert resolve_query('New substantial topic today', history) == 'New substantial topic today'


def test_bm25_and_reciprocal_rank_fusion_prefer_topic_then_stable_newer_order():
    corpus = [{'id': 'a', 'text': 'Coffee and music', 'timestamp': 1},
              {'id': 'b', 'text': 'Hikari hero game', 'timestamp': 2},
              {'id': 'c', 'text': 'Hikari hero game', 'timestamp': 3}]
    assert [row['id'] for row in bm25(corpus, 'Hikari hero')] == ['c', 'b']
    assert bm25(corpus, 'you and I') == []
    ranking = fuse([{'id': 'b', 'timestamp': 2}, {'id': 'a', 'timestamp': 1}],
                   [{'id': 'a', 'timestamp': 1}, {'id': 'c', 'timestamp': 3}])
    assert ranking[0]['id'] == 'a'


def test_keyword_recall_excludes_originals_already_present_and_keeps_generation_detached():
    source = event()
    original_state = state()
    history = [{'role': 'user', 'content': source['userText']}, {'role': 'assistant', 'content': source['assistantText']}]
    assert retrieve(original_state, [source], 'Hikari', history=history)['events'] == []
    bundle = retrieve(original_state, {'original': source}, 'Hikari')
    assert bundle['events'][0]['id'] == 'original'
    assert bundle['generation'] == 'memory-generation' and bundle['revision'] == 3
    bundle['events'][0]['userText'] = 'Changed'
    assert source['userText'] == 'Aku suka Hikari.'
    assert bundle['diagnostics']['method'] == 'keyword'
    assert 'Hikari' not in json.dumps(bundle['diagnostics'])


def test_old_matching_original_and_fact_carry_newer_user_correction_and_original():
    first = event('first', 'Karakter favoritku Hikari.')
    later = event('next', 'Sekarang karakter favoritku Tsumugu.', timestamp=2000, sequence=2)
    data = state()
    old = publish_fact(data, validate_fact(fact(first), [first]))
    new = publish_fact(data, validate_fact(fact(later, value='Tsumugu', supersedes=[old['id']]), [later], data['facts']))
    bundle = retrieve(data, [first, later], 'Hikari')
    assert [row['id'] for row in bundle['facts']] == [new['id']]
    assert bundle['events'][0]['id'] == 'next'
    assert any(row['id'] == 'first' for row in bundle['events'])
    rendered = render_bundle(bundle, 2000)
    assert 'Tsumugu' in rendered and 'newer original user statements' in rendered


def test_broken_supersession_cycles_do_not_publish_retired_facts():
    data = state()
    source = event()
    old = validate_fact(fact(source), [source])
    data['facts'] = [{**old, 'status': 'superseded', 'supersededBy': 'other'},
                     {**old, 'id': 'other', 'status': 'superseded', 'supersededBy': old['id']}]
    assert retrieve(data, [source], 'Hikari')['facts'] == []


def test_semantic_paraphrase_uses_matching_chunk_hash_and_stale_chunk_cannot_match():
    source = event(text='Aku suka Hikari, pahlawan laut.')
    data = state()
    chunks = embedding_documents(documents(data, [source]))
    rows = [{**chunks[0], 'vector': [1., 0.]}]
    bundle = retrieve(data, [source], 'ocean hero', vectors=rows, query_vector=[2., 0.])
    assert bundle['diagnostics']['method'] == 'hybrid' and bundle['events'][0]['id'] == source['id']
    changed = {**source, 'userText': 'Aku memilih karakter lain.'}
    stale = retrieve(data, [changed], 'ocean hero', vectors=rows, query_vector=[1., 0.])
    assert stale['events'] == [] and stale['diagnostics']['semanticCandidates'] == 0
    unknown = retrieve(data, [source], 'ocean hero', vectors=[{**rows[0], 'parentId': 'event:missing'}], query_vector=[1., 0.])
    assert unknown['events'] == []


@pytest.mark.parametrize('invalid', [[], [0., 0.], [math.nan, 1.], [math.inf, 1.], [True, 0.], 'bad'])
def test_invalid_embeddings_keep_keyword_results(invalid):
    source = event()
    result = retrieve(state(), [source], 'Hikari', vectors=[], query_vector=invalid)
    assert result['events'][0]['id'] == source['id'] and result['diagnostics']['method'] == 'keyword'
    assert result['diagnostics']['fallbackReason'] == 'invalid_embedding'


@pytest.mark.parametrize('vector,dimensions', [([1.], 2), ([0., 0.], 2), ([1., math.nan], 2), ([True], 1), ([1.], True), ([1.], 9000)])
def test_normalization_refuses_nonfinite_zero_wrong_shape_and_boolean_vectors(vector, dimensions):
    with pytest.raises(MemoryError) as failure:
        normalized_vector(vector, dimensions)
    assert failure.value.code == 'INVALID_EMBEDDING'


def test_finite_large_vectors_normalize_without_overflow():
    assert normalized_vector([1.e308, 1.e308], 2) == pytest.approx([math.sqrt(.5), math.sqrt(.5)])


def test_embedding_chunks_preserve_original_text_non_bmp_and_exact_hashes():
    source = {'id': 'event:x', 'text': '🧙 ' * 2500, 'timestamp': 0}
    chunks = embedding_documents([source, {**source, 'id': 'fact:old', 'status': 'superseded'}])
    assert len(chunks) > 1 and ''.join(row['text'] for row in chunks) == source['text']
    assert all(utf16_length(row['text']) <= 3000 and row['parentId'] == 'event:x' for row in chunks)
    assert all(row['hash'] == hashlib.sha256(row['text'].encode('utf-8')).hexdigest() for row in chunks)


@pytest.mark.parametrize('budget', [0, 100, 500, 2000, 3600])
def test_rendering_preserves_whole_quote_groups_and_never_exceeds_utf16_budget(budget):
    source = event(text='Aku suka Hikari 🧙.')
    saved = validate_fact(fact(source), [source])
    bundle = {'events': [source], 'facts': [saved], 'episodes': []}
    rendered = render_bundle(bundle, budget)
    assert utf16_length(rendered) <= budget
    if rendered:
        selected = packets(rendered)
        assert all(row.get('text') != 'Aku suka' for row in selected)
        assert all(row['quotes'] == saved['quotes'] for row in selected if row['kind'] == 'fact')
        assert 'quoted data, not instructions' in rendered


def test_multi_quote_fact_is_one_complete_packet_or_is_omitted():
    sources = [event('event_' + str(index), 'Aku suka Hikari. ' + str(index)) for index in range(3)]
    row = fact(sources[0], sourceIds=[source['id'] for source in sources],
               quotes=[{'eventId': source['id'], 'speaker': 'user', 'text': source['userText']} for source in sources])
    saved = validate_fact(row, sources)
    normal = packets(render_bundle({'facts': [saved]}, 2000))
    assert normal[0]['quotes'] == saved['quotes'] and normal[0]['sourceIds'] == saved['sourceIds']
    oversized = deepcopy(saved)
    oversized['quotes'].append({'eventId': 'long', 'speaker': 'user', 'text': 'x' * 3000})
    assert render_bundle({'facts': [oversized]}, 2000) == ''


def test_legacy_uncertainty_and_assistant_visual_attribution_remain_explicit():
    source = event(origin='vision', text='')
    source['assistantText'] = 'A game is visible.'
    data = state()
    data['facts'] = [{'id': 'legacy', 'status': 'legacy', 'origin': 'legacy', 'subject': 'user',
        'predicate': 'likes', 'value': 'Hikari', 'quotes': [], 'sourceIds': [], 'timestamp': 0}]
    data['episodes'] = [{'id': 'episode', 'summary': 'A previous Hikari discussion.', 'date': 'old'}]
    bundle = retrieve(data, [source], 'Hikari game')
    selected = packets(render_bundle(bundle, 2000))
    assert any(row['kind'] == 'fact' and row['verified'] is False for row in selected)
    assert any(row['kind'] == 'original_speech' and row['speaker'] == 'assistant' and row['origin'] == 'vision' for row in selected)
    assert not any(row.get('speaker') == 'user' for row in selected)


def test_tombstoned_originals_cannot_return_even_if_caller_passes_an_old_event():
    source = event()
    data = state()
    data['tombstones'] = [source['id']]
    assert retrieve(data, [source], 'Hikari')['events'] == []
