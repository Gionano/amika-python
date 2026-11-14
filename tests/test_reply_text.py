"""Reference tag, spoken-text and per-segment sentence fixtures."""

import json

import pytest

from amika.conversation.reply_stream import ReplyStream
from amika.conversation.reply_text import (SentenceMerger, StreamingTagSanitizer,
    normalize_tts_text, resolve_tts_params, sanitize_speech_text, spoken_sentence_count)


def compact(value):
    return ' '.join(value.split())


@pytest.mark.parametrize('raw, expected', [
    ('Wah!!! Senang???? Tunggu......', 'Wah!!! Senang??? Tunggu...'),
    ('Aku suka nasi, kopi — dan kamu! Benar?', 'Aku suka nasi, kopi — dan kamu! Benar?'),
    ('## Halo **sayang**! `Aku` _senang_ 😊🔥', 'Halo sayang! Aku senang'),
    ('Aku [suka](https://example.invalid/info) kopi. Baca https://example.invalid/a ya!', 'Aku suka kopi. Baca ya!'),
    ('Halo\0 sayang\x07!\tAku\nbaik.', 'Halo sayang! Aku baik.'),
    ('Harga 3.14 itu benar, kok... ya?!', 'Harga 3.14 itu benar, kok... ya?!'),
    ('Aku senang 👩🏽‍💻🇮🇩❤️ 123.', 'Aku senang 123.'),
    ('Math ∑ ½ ℉ 1️⃣. https://example.invalid/a?!', 'Math ∑ ½ ℉ . ?!'),
    ('A ![cat](local.png) B', 'A cat B')])
def test_reference_normalizer_preserves_spoken_words_and_nonemoji_symbols(raw, expected):
    assert normalize_tts_text(raw) == expected


@pytest.mark.parametrize('raw, expected', [
    ('Halo [[laughs]] sayang!', 'Halo sayang!'),
    ('Halo [unknown [laughs] content] sayang!', 'Halo sayang!'),
    ('Halo (aku [laughs] senang) sayang!', 'Halo (aku senang) sayang!'),
    ('Halo [unfinished', 'Halo'), ('(happy', ''), ('(Aku [unknown', '(Aku'),
    ('([unknown) Halo]', '() Halo'), ('[Aku](https://example.invalid/(a))', 'Aku)'),
    ('( Aku [unknown] sayang )', '( Aku sayang )'),
    ('[Aku [laughs] (happy) senang](https://example.invalid/)', 'Aku senang')])
def test_every_tag_split_keeps_prose_and_link_labels_without_unknown_tags(raw, expected):
    for split in range(len(raw) + 1):
        sanitizer = StreamingTagSanitizer()
        pieces = [sanitizer.push(raw[:split]), sanitizer.push(raw[split:]), sanitizer.finish()]
        assert compact(''.join(piece[0] for piece in pieces)) == expected
        assert compact(''.join(piece[1] for piece in pieces)) == expected


def test_inline_tags_are_speech_only_allowlisted_capped_and_reset_at_sentence_boundaries():
    params = {'inlineTags': {'enabled': True, 'allowList': ['laughs', 'sigh', 'break']}}
    display, speech = sanitize_speech_text('[laughs] Halo [invented] (break) [sigh]! [sigh] Lagi.', params)
    assert compact(display) == 'Halo ! Lagi.'
    assert speech.count('[laughs]') == 1 and speech.count('[break]') == 1 and speech.count('[sigh]') == 1
    assert 'invented' not in speech


@pytest.mark.parametrize('closed', [True, False])
def test_deep_sanitizer_is_iterative_and_retains_parentheses(closed):
    depth = 8192
    suffix = ')' * depth if closed else ' ' * depth
    raw = '(' * depth + 'Aku [unknown] (happy) sayang!' + suffix
    expected = '(' * depth + 'Aku   sayang!' + suffix
    assert sanitize_speech_text(raw) == (expected, expected)


def test_nested_inline_allowances_and_link_label_default_policy():
    params = {'inlineTags': {'enabled': True, 'allowList': ['laughs', 'sigh', 'break']}}
    _, speech = sanitize_speech_text('(' * 512 + 'Aku [laughs] (benar [sigh]) [break]' + ')' * 512 + ' [sigh]', params)
    assert speech.count('[laughs]') == 1 and speech.count('[sigh]') == 1 and '[break]' not in speech
    display, speech = sanitize_speech_text('[Aku [laughs] (happy) senang](https://example.invalid/) [sigh]', params)
    assert display == 'Aku   senang ' and speech == 'Aku   senang [sigh]'


def test_custom_unicode_legacy_name_lowercase_expansion_is_stripped():
    name = 'İ' * 32
    assert sanitize_speech_text(f'Halo ({name.lower()}) sayang!', {
        'expression': {'emotionTagMap': {'kagum': f'[{name}]'}}}) == ('Halo  sayang!', 'Halo  sayang!')


def test_merger_uses_spoken_utf16_budget_and_never_crosses_maximum():
    merger = SentenceMerger({'expression': {'mergeShortSentences': {'minChars': 10, 'maxChars': 15}}})
    assert merger.push('[happy] Ya!') == []
    assert merger.push('1234567890123456.') == ['[happy] Ya!', '1234567890123456.']
    assert merger.finish() == []


def test_punctuation_tags_urls_and_emoji_do_not_count_as_spoken_sentences():
    assert spoken_sentence_count('[happy] !!! 😊 https://example.invalid/ ') == 0
    assert spoken_sentence_count('Harga 3.14. [laughs] Halo! (aku) baik.') == 3


@pytest.mark.parametrize('input_value, expected', [(-50, 0), (800, 400), (float('nan'), 150), (220, 220)])
def test_pause_defaults_and_clamps_are_detached(input_value, expected):
    source = {'expression': {'segmentPauseMs': input_value}}
    params = resolve_tts_params(source)
    assert params['expression']['segmentPauseMs'] == expected
    params['inlineTags']['allowList'].clear()
    assert resolve_tts_params()['inlineTags']['allowList']


def reply(raw, params=None, available=True, size=None):
    stream = ReplyStream(tts_available=available, tts_params=params)
    parts = [raw] if size is None else [raw[index:index + size] for index in range(0, len(raw), size)]
    return [event for part in parts for event in stream.push(part)] + list(stream.finish())


def sentence_events(events):
    return [dict(event) for event in events if event['type'] == 'sentence']


def test_first_complete_sentence_is_available_before_provider_finishes():
    stream = ReplyStream(tts_available=True)
    events = stream.push('{"segments":[{"register":"serious","emotion":"kagum","speechEmotion":"excited","text":"Wah! ')
    assert sentence_events(events) == [{'type': 'sentence', 'text': 'Wah!', 'emotion': 'kagum',
        'segmentId': 0, 'pauseBeforeMs': 0, 'pauseAfterMs': 200, 'register': 'serious', 'speechEmotion': 'excited'}]
    events = list(stream.push('Kamu berhasil."},{"emotion":"sayang","text":"Aku senang."}]}')) + list(stream.finish())
    assert [event['text'] for event in sentence_events(events)] == ['Kamu berhasil.', 'Aku senang.']


@pytest.mark.parametrize('size', [None, 1, 7, 19])
def test_segment_boundaries_flush_without_mixing_tones_or_losing_display_spaces(size):
    raw = json.dumps({'segments': [
        {'emotion': 'sedih', 'speechEmotion': 'sad', 'text': 'Aku sedih. Masih kepikiran.'},
        {'emotion': 'sayang', 'speechEmotion': 'compassionate', 'text': 'Tapi kamu di sini. Aku lebih tenang.'}]})
    params = {'expression': {'sentencePauseMs': 0, 'earlyFirstSentence': False,
        'mergeShortSentences': {'minChars': 100, 'maxChars': 180}}}
    events = reply(raw, params, size=size)
    assert sentence_events(events) == [
        {'type': 'sentence', 'text': 'Aku sedih. Masih kepikiran.', 'emotion': 'sedih', 'speechEmotion': 'sad',
            'segmentId': 0, 'pauseBeforeMs': 0, 'pauseAfterMs': 0},
        {'type': 'sentence', 'text': 'Tapi kamu di sini. Aku lebih tenang.', 'emotion': 'sayang',
            'speechEmotion': 'compassionate', 'segmentId': 1, 'pauseBeforeMs': 150, 'pauseAfterMs': 0}]
    assert ''.join(event['text'] for event in events if event['type'] == 'delta') == (
        'Aku sedih. Masih kepikiran. Tapi kamu di sini. Aku lebih tenang.')


def test_empty_segments_do_not_add_pauses_or_leak_partial_tags_to_the_next_segment():
    raw = json.dumps({'segments': [{'text': '[unknown]'}, {'emotion': 'kagum', 'text': 'Wah! Kamu berhasil. [un'},
        {'emotion': 'sayang', 'text': '[laughs] Aku senang. Terima kasih.'}]})
    events = reply(raw, {'expression': {'segmentPauseMs': 240}, 'inlineTags': {'enabled': True}}, size=1)
    assert [event['pauseBeforeMs'] for event in sentence_events(events)] == [0, 0, 40, 0]
    assert all(event['pauseAfterMs'] == 200 for event in sentence_events(events))
    assert '[laughs]' in sentence_events(events)[2]['text']
    assert 'unknown' not in ''.join(event['text'] for event in events if event['type'] == 'delta')


@pytest.mark.parametrize('early, expected', [(True, ['Ya!', 'Baiklah. Besok kita pergi bersama.']),
    (False, ['Ya! Baiklah. Besok kita pergi bersama.'])])
def test_only_first_complete_sentence_bypasses_merging(early, expected):
    raw = '{"emotion":"sayang","text":"Ya! Baiklah. Besok kita pergi bersama."}'
    params = {'expression': {'sentencePauseMs': 0, 'earlyFirstSentence': early,
        'mergeShortSentences': {'minChars': 40, 'maxChars': 180}}}
    assert [event['text'] for event in sentence_events(reply(raw, params))] == expected
    # No TTS means individual boundaries, even with merging requested.
    assert [event['text'] for event in sentence_events(reply(raw, params, available=False))] == [
        'Ya!', 'Baiklah.', 'Besok kita pergi bersama.']


@pytest.mark.parametrize('available, selection, expected', [(True, 'native', 'sad'),
    (True, 'mapped', None), (False, 'native', None)])
def test_native_speech_selection_is_independent_of_avatar_emotion(available, selection, expected):
    raw = '{"segments":[{"emotion":"invented","speechEmotion":"sad","text":"Halo!"}]}'
    event = sentence_events(reply(raw, {'expression': {'selection': selection}}, available=available))[0]
    assert event['emotion'] == 'netral' and event.get('speechEmotion') == expected
