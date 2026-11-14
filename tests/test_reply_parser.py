"""Fragmented provider JSON cannot spoof metadata or expose raw control data."""

import json

import pytest

from amika.conversation.reply_parser import (MAX_DEPTH, MAX_HEADER_CHARS, MAX_RAW_BYTES,
    MAX_SEGMENTS, LegacyReplyParser, StructuredReplyParser, take_sentence, utf16_clip, utf16_length)
from amika.providers import ProviderError


def collect(raw, split=None):
    parser = StructuredReplyParser()
    parts = [raw] if split is None else [raw[:split], raw[split:]]
    return [event for part in parts for event in parser.push(part)] + list(parser.finish())


def text(events):
    return ''.join(event['text'] for event in events if event['type'] == 'delta')


def test_every_segment_split_keeps_escaped_unicode_and_independent_frozen_choices():
    raw = json.dumps({'segments': [
        {'register': 'serious', 'emotion': 'kagum', 'speechEmotion': 'excited', 'text': 'Wah! "é" 👩🏽‍💻. '},
        {'register': 'intimate', 'emotion': 'sayang', 'speechEmotion': 'compassionate', 'text': '{Tenang!}'}]})
    for split in range(len(raw) + 1):
        events = collect(raw, split)
        assert text(events) == 'Wah! "é" 👩🏽‍💻. {Tenang!}'
        starts = [event for event in events if event['type'] == 'segment_start']
        assert [(event['segmentId'], event['emotion'], event['speechEmotion'], event['register'])
            for event in starts] == [(0, 'kagum', 'excited', 'serious'), (1, 'sayang', 'compassionate', 'intimate')]
        assert len([event for event in events if event['type'] == 'segment_end']) == 2
        with pytest.raises(TypeError):
            starts[0]['emotion'] = 'marah'


def test_nested_duplicate_late_and_invalid_metadata_cannot_change_segment_choices():
    raw = ('{"segments":[null,{"other":{"emotion":"marah","text":"wrong"},'
        '"emotion":"sayang","speechEmotion":"calm","speechEmotion":"angry",'
        '"register":"invented","text":"Halo!","emotion":"marah"},'
        '{"text":"Tenang!","emotion":"marah"}]}')
    events = collect(raw)
    starts = [event for event in events if event['type'] == 'segment_start']
    assert [(event['emotion'], event.get('speechEmotion'), event.get('register')) for event in starts] == [
        ('sayang', 'calm', 'casual'), ('netral', None, None)]
    assert text(events) == 'Halo!Tenang!'


@pytest.mark.parametrize('raw', ['Contoh {"segments":[{"text":"keep"}]} biasa.',
    '  plain text', 'hello ```json {"text":"example"}'])
def test_plain_reply_keeps_json_examples_and_fragmented_leading_whitespace(raw):
    for split in range(len(raw) + 1):
        assert text(collect(raw, split)) == raw


def test_fenced_legacy_unicode_escapes_decode_without_lone_surrogates():
    parser = StructuredReplyParser()
    raw = '```json\n{"register":"polite","emotion":"malu","text":"Aku \\u00e9 \\ud83d\\ude0a"}\n```'
    events = [event for char in raw for event in parser.push(char)] + list(parser.finish())
    assert text(events) == 'Aku é 😊'
    assert all(event.get('text', '').encode('utf-8') is not None for event in events)


@pytest.mark.parametrize('escape', ['\\ud800', '\\udc00', '\\ud800x', '\\ud800\\u0041',
    '\\uZZZZ', '\\x41', '\\u0000'])
def test_malformed_escapes_fail_native_admission(escape):
    with pytest.raises(ProviderError) as caught:
        collect('{"text":"' + escape + '"}')
    assert caught.value.code == 'BAD_RESPONSE'


@pytest.mark.parametrize('prefix', ['{"text":"', '{"segments":[{"text":"'])
def test_incomplete_string_never_flushes_a_final_sentence(prefix):
    with pytest.raises(ProviderError):
        collect(prefix + 'unfinished\\ud800')


def test_large_one_chunk_reply_bounds_its_header_not_its_text():
    value = 'a' * (MAX_HEADER_CHARS + 1)
    assert text(collect(json.dumps({'text': value}))) == value
    assert text(collect(json.dumps({'segments': [{'text': value}]}))) == value
    with pytest.raises(ProviderError):
        collect('{"other":"' + value + '","text":"x"}')


def test_raw_segment_and_depth_limits_bound_admission():
    with pytest.raises(ProviderError):
        collect('a' * (MAX_RAW_BYTES + 1))
    with pytest.raises(ProviderError):
        collect(json.dumps({'segments': [{'text': 'x'}] * (MAX_SEGMENTS + 1)}))
    with pytest.raises(ProviderError):
        collect('{"other":' + '[' * (MAX_DEPTH + 1) + '0' + ']' * (MAX_DEPTH + 1) + ',"text":"x"}')


def test_top_level_reflection_requires_completed_json_and_stays_out_of_text():
    raw = json.dumps({'mode': 'say+think', 'status': 'unfinished', 'segments': [
        {'text': 'Hello!', 'reflectionRequest': 'nested private'}],
        'reflectionRequest': ' \0\x7fGoal ' + '👩' * 300})
    parser = StructuredReplyParser()
    events = list(parser.push(raw))
    assert not any('reflectionRequest' in event for event in events)
    final = parser.finish()
    request = next(event['reflectionRequest'] for event in final if 'reflectionRequest' in event)
    assert utf16_length(request) <= 500 and '\0' not in request and '\x7f' not in request
    assert text(events) == 'Hello!' and 'private' not in request
    assert not any('reflectionRequest' in event for event in collect(raw[:-1]))
    assert parser.finish() == ()


def test_utf16_budget_clip_never_splits_an_astral_character():
    assert utf16_length('a👩') == 3
    assert utf16_clip('a👩b', 2) == 'a'
    assert utf16_clip('a👩b', 3) == 'a👩'


@pytest.mark.parametrize('buffer, expected', [
    ('Halo dunia. Sisa teks', ('Halo dunia.', 'Sisa teks')),
    ('Belum selesai', None), ('Harga 3.14 dolar ', None),
    ('Wah, keren?! Terus?', ('Wah, keren?!', 'Terus?')),
    ('Baris satu\nBaris dua', ('Baris satu', 'Baris dua')),
    ('Wait...', None), ('Hello.\tNext', ('Hello.', 'Next')),
    ('Hello.\rNext', None), ('3.14! Done', ('3.14!', 'Done'))])
def test_reference_incremental_sentence_boundaries(buffer, expected):
    assert take_sentence(buffer) == expected


def test_legacy_finish_is_single_use():
    parser = LegacyReplyParser()
    parser.push('plain')
    assert parser.finish() == [{'type': 'emotion', 'emotion': 'netral'}]
    assert parser.finish() == []
    with pytest.raises(ProviderError):
        parser.push('late')
