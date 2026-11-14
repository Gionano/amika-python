"""Reference repeated-opening and metadata retention regressions."""

import pytest

from amika.conversation.continuation import ReplyContinuationGuard


def delta(text, speech=None, segment=None):
    return {'type': 'delta', 'text': text, 'speechText': text if speech is None else speech,
        **({'segmentId': segment} if segment is not None else {})}


def collect(guard, events):
    return [output for event in events for output in guard.push(event)] + list(guard.finish())


def display(events):
    return ''.join(event['text'] for event in events if event['type'] == 'delta')


def speech(events):
    return ''.join(event['speechText'] for event in events if event['type'] == 'delta')


@pytest.mark.parametrize('reaction, opening', [('Ya gitu doang?', 'Ya gitu doang?'),
    ('Halo, sayang.', 'HALO JUGA, SAYANG!'), ('Aku dengar.', 'Aku dengar. Aku dengar!'),
    ('Ｃａｆé 3.14.', 'café 3.14.')])
def test_every_split_suppresses_only_repeated_openings(reaction, opening):
    raw = opening + ' Kita pelan-pelan dulu. ' + reaction
    for split in range(len(raw) + 1):
        guard = ReplyContinuationGuard(spoken_text=reaction)
        events = collect(guard, [delta(raw[:split]), delta(raw[split:])])
        assert display(events) == 'Kita pelan-pelan dulu. ' + reaction
        assert speech(events) == display(events)
        assert guard.removed_sentences >= 1


@pytest.mark.parametrize('text', ['"Aku dengar." itu candaan.', 'Aku suka ide itu.', 'Aku de', 'Ya gitu juga doang?'])
def test_shared_prefix_quoted_discussion_and_nonmatching_tail_survive(text):
    guard = ReplyContinuationGuard(spoken_text='Aku dengar.' if text != 'Ya gitu juga doang?' else 'Ya gitu doang?')
    assert display(collect(guard, [delta(text)])) == text
    assert guard.removed_sentences == 0


def test_discarded_inline_tags_drop_and_trailing_tags_keep_alignment():
    for events in ([delta('', '[sigh]'), delta('Aku dengar. Kamu masih capek?', 'Aku dengar. [laughs]Kamu masih capek?')],
        [delta('Aku dengar. ', '[sigh]Aku dengar. [laughs]'), delta('Kamu masih capek?')],
        [delta(' Aku dengar. Kamu masih capek?', '[sigh]Aku dengar. [laughs]Kamu masih capek?')]):
        output = collect(ReplyContinuationGuard(spoken_text='Aku dengar.'), events)
        assert display(output) == 'Kamu masih capek?'
        assert speech(output) == '[laughs]Kamu masih capek?'


def test_removed_segments_drop_tone_and_unpunctuated_duplicate_closes_at_boundary():
    events = [
        {'type': 'segment_start', 'segmentId': 0, 'emotion': 'sedih'},
        {'type': 'emotion', 'segmentId': 0, 'emotion': 'sedih'}, delta('Aku dengar', '[sigh]Aku dengar', 0),
        {'type': 'segment_end', 'segmentId': 0},
        {'type': 'segment_start', 'segmentId': 1, 'emotion': 'sayang', 'register': 'intimate'},
        delta(' Kamu masih capek?', '[whisper]Kamu masih capek?', 1), {'type': 'segment_end', 'segmentId': 1}]
    output = collect(ReplyContinuationGuard(spoken_text='Aku dengar.'), events)
    assert display(output).strip() == 'Kamu masih capek?' and speech(output) == '[whisper]Kamu masih capek?'
    assert all(event['segmentId'] == 1 for event in output)
    with pytest.raises(TypeError):
        output[0]['emotion'] = 'marah'
    assert events[2]['text'] == 'Aku dengar'


def test_entire_duplicate_retains_private_control_only():
    metadata = {'type': 'reply_metadata', 'reflectionRequest': 'Helpful follow-up.'}
    output = collect(ReplyContinuationGuard(spoken_text='Aku dengar.'), [
        {'type': 'emotion', 'emotion': 'sayang'}, delta('Aku dengar.'), metadata])
    assert output == [metadata]


def test_pending_utf16_and_event_budgets_release_instead_of_growing_indefinitely():
    guard = ReplyContinuationGuard(spoken_text='A' * 100, max_pending_chars=12)
    assert guard.push(delta('AAAA')) == ()
    assert display(guard.push(delta('AAAA'))) == 'AAAAAAAA'
    assert not guard.pending and display(guard.push(delta('BBBB'))) == 'BBBB'
    guard = ReplyContinuationGuard(spoken_text='Aku dengar.')
    assert sum(len(guard.push({'type': 'register', 'register': 'casual'})) for _ in range(600)) == 600
    assert not guard.pending


def test_no_reaction_passes_sanitized_events_unchanged():
    events = [{'type': 'emotion', 'emotion': 'sayang'}, delta('Halo, sayang.')]
    assert collect(ReplyContinuationGuard(), events) == events
