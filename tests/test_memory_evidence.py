"""Literal evidence, source attribution and correction regression scenarios."""

from copy import deepcopy
import json

import pytest

from amika.memory.evidence import parse_writer_result, publish_fact, utf16_length, validate_fact
from amika.memory.errors import MemoryError


def event(identity='original', text='Aku suka Hikari.', *, timestamp=1000, sequence=1, origin='conversation'):
    return {'id': identity, 'timestamp': timestamp, 'sequence': sequence, 'origin': origin,
            'userText': text, 'assistantText': 'Okay, I heard you.'}


def fact(source, predicate='favorite_character', value='Hikari', **extra):
    return {'subject': 'user', 'predicate': predicate, 'value': value, 'category': 'preference',
            'sourceIds': [source['id']], 'quotes': [{'eventId': source['id'], 'speaker': 'user',
                                                  'text': source['userText']}], **extra}


def rejected(row, sources, *, existing=(), code='INVALID_EVIDENCE'):
    with pytest.raises(MemoryError) as failure:
        validate_fact(row, sources, existing)
    assert failure.value.code == code


def test_literal_source_and_meaningful_personal_statement_are_preserved_without_mutation():
    source = event()
    row = fact(source)
    before = deepcopy(row)
    accepted = validate_fact(row, {source['id']: source})
    assert accepted['quotes'] == [{'eventId': 'original', 'speaker': 'user', 'text': source['userText'],
                                  'start': 0, 'end': len(source['userText'])}]
    assert accepted['origin'] == 'extracted' and accepted['status'] == 'active'
    assert accepted['timestamp'] == 1000 and accepted['sequence'] == 1
    assert row == before and accepted['id'].startswith('fact_')
    assert validate_fact(row, [source]) == accepted


@pytest.mark.parametrize('changes', [
    {'sourceIds': ['unknown']},
    {'quotes': [{'eventId': 'original', 'speaker': 'assistant', 'text': 'Okay, I heard you.'}]},
    {'quotes': [{'eventId': 'original', 'speaker': 'user', 'text': 'I prefer Hikari.'}]},
    {'quotes': [{'eventId': 'original', 'speaker': 'user', 'text': 'Hikari'}]},
    {'quotes': [{'eventId': [], 'speaker': 'user', 'text': 'Aku suka Hikari.'}]},
    {'sourceIds': []}, {'sourceIds': [False]}, {'quotes': []}, {'predicate': ''}, {'value': 'x' * 1001},
])
def test_unsupported_sources_speakers_and_rewritten_quotes_cannot_establish_user_facts(changes):
    source = event()
    rejected(fact(source, **changes), [source])


@pytest.mark.parametrize('original', [
    'Apakah aku suka Hikari?', 'Kalau aku suka Hikari, apa kamu setuju?',
    'Dia bilang, "aku suka Hikari".', 'Manaka berkata: "aku suka Hikari".',
    'If I like Hikari, what would you say?', 'Someone says, "I like Hikari".',
    'Do I like Hikari?', 'Suppose I like Hikari.',
])
def test_shortening_question_conditional_or_reported_speech_does_not_remove_its_context(original):
    source = event(text=original)
    quoted = 'aku suka Hikari' if 'aku suka Hikari' in original else 'I like Hikari'
    row = fact(source, quotes=[{'eventId': source['id'], 'speaker': 'user', 'text': quoted}])
    rejected(row, [source])


@pytest.mark.parametrize('origin', ['vision', 'proactive'])
def test_visual_and_proactive_speech_cannot_establish_user_self_disclosure(origin):
    source = event(origin=origin)
    rejected(fact(source), [source])


def test_assistant_assertions_remain_attributed_assistant_claims():
    source = event()
    source['assistantText'] = 'I enjoy Hikari.'
    row = fact(source, subject='assistant', quotes=[{'eventId': source['id'], 'speaker': 'assistant',
                                                   'text': source['assistantText']}])
    accepted = validate_fact(row, [source])
    assert accepted['status'] == 'assistant_claim' and accepted['quotes'][0]['speaker'] == 'assistant'
    rejected({**row, 'subject': 'user'}, [source])


def test_non_bmp_quote_spans_and_bounds_use_utf16_units():
    source = event(text='🧙. Aku suka Hikari 😺.')
    text = 'Aku suka Hikari 😺.'
    accepted = validate_fact(fact(source, quotes=[{'eventId': source['id'], 'speaker': 'user', 'text': text}]), [source])
    quote = accepted['quotes'][0]
    assert quote['start'] == 4 and quote['end'] == 4 + utf16_length(text)
    encoded = source['userText'].encode('utf-16-le')
    assert encoded[quote['start'] * 2:quote['end'] * 2].decode('utf-16-le') == text
    rejected(fact(source, value='😀' * 501), [source])


@pytest.mark.parametrize('text', [
    '```json\n{"facts":[]}\n```', '[]', 'null', '{"facts":{}}',
    '{"facts":[],"facts":[]}', '{"facts":[{"value":NaN}]}',
    json.dumps({'facts': [{}] * 65}), 'x' * (256 * 1024 + 1),
])
def test_writer_output_requires_bounded_unambiguous_json(text):
    with pytest.raises(MemoryError) as failure:
        parse_writer_result(text)
    assert failure.value.code == 'INVALID_EVIDENCE'


def test_empty_and_valid_writer_results_remain_supported():
    assert parse_writer_result(' {"facts":[]} ') == []
    source = event()
    assert parse_writer_result(json.dumps({'facts': [fact(source)]})) == [fact(source)]


def test_additive_likes_coexist_singletons_conflict_and_explicit_correction_revives_previous_value():
    state = {'facts': []}
    first, second = event('first'), event('second', 'Aku suka kopi.', timestamp=2000, sequence=2)
    for source, value in ((first, 'Hikari'), (second, 'kopi')):
        publish_fact(state, validate_fact(fact(source, 'likes', value), [source], state['facts']))
    assert [row['status'] for row in state['facts']] == ['active', 'active']
    old = publish_fact(state, validate_fact(fact(first), [first], state['facts']))
    other = publish_fact(state, validate_fact(fact(second, value='Tsumugu'), [second], state['facts']))
    assert old['status'] == other['status'] == 'uncertain'
    correction = event('third', 'Ralat, sekarang karakter favoritku Hikari.', timestamp=3000, sequence=3)
    changed = publish_fact(state, validate_fact(fact(correction, supersedes=[other['id']]), [correction], state['facts']))
    assert other['status'] == 'superseded' and other['supersededBy'] == changed['id']
    assert changed['status'] == 'active' and changed['id'] == old['id']
    assert any(row['eventId'] == 'third' for row in changed['quotes'])
    rejected(fact(first, supersedes=[other['id']]), [first], existing=state['facts'], code='INVALID_CORRECTION')


def test_same_time_correction_requires_later_original_sequence():
    first = event(text='Karakter favoritku Hikari.')
    old = validate_fact(fact(first), [first])
    next_event = event('next', 'Sekarang karakter favoritku Tsumugu.', sequence=2)
    valid = validate_fact(fact(next_event, value='Tsumugu', supersedes=[old['id']]), [next_event], [old])
    assert valid['supersedes'] == [old['id']]
    for sequence in (0, 1):
        early = {**next_event, 'sequence': sequence}
        rejected(fact(early, value='Tsumugu', supersedes=[old['id']]), [early], existing=[old], code='INVALID_CORRECTION')


@pytest.mark.parametrize('order', [('old', 'new'), ('new', 'old')])
def test_same_batch_source_corrections_remain_effective_when_older_extraction_finishes_late(order):
    first = event('first', 'Karakter favoritku Hikari.')
    later = event('next', 'Sekarang karakter favoritku Tsumugu.', timestamp=2000, sequence=2)
    sources = [first, later]
    state = {'facts': []}
    rows = {'old': fact(first), 'new': fact(later, value='Tsumugu', supersedesSourceIds=['first'])}
    for key in order:
        publish_fact(state, validate_fact(rows[key], sources, state['facts']))
    old = next(row for row in state['facts'] if row['value'] == 'Hikari')
    new = next(row for row in state['facts'] if row['value'] == 'Tsumugu')
    assert old['status'] == 'superseded' and old['supersededBy'] == new['id'] and new['status'] == 'active'


def test_corrections_cannot_link_unknown_different_key_later_or_same_original_sources():
    first = event()
    existing = validate_fact(fact(first, 'name', 'Budi'), [first])
    changed = event('next', 'Ralat, sekarang favoritku Tsumugu.', timestamp=2000, sequence=2)
    rejected(fact(changed, value='Tsumugu', supersedes=[existing['id']]), [changed], existing=[existing], code='INVALID_CORRECTION')
    rejected(fact(changed, supersedes=['missing']), [changed], code='INVALID_CORRECTION')
    rejected(fact(changed, supersedesSourceIds=['next']), [changed], code='INVALID_CORRECTION')
    rejected(fact(first, supersedesSourceIds=['next']), [first, changed], code='INVALID_CORRECTION')


def test_idempotent_publication_preserves_single_fact_and_detaches_validated_input():
    source = event()
    validated = validate_fact(fact(source), [source])
    state = {'facts': []}
    saved = publish_fact(state, validated)
    assert publish_fact(state, validated) is saved and len(state['facts']) == 1
    validated['quotes'][0]['text'] = 'mutated'
    assert saved['quotes'][0]['text'] == source['userText']
