"""Source windows, capture freshness and actual filter owner retirement."""

from dataclasses import replace
import json

import pytest

from amika.providers import ProviderError
from amika.vision.commentary import CommentaryState, parse_commentary


HISTORY = ({'role': 'user', 'content': 'Keep watching this game with me.'},
    {'role': 'assistant', 'content': 'I will watch the selected screen.'})


def state():
    result = CommentaryState()
    assert result.set_source('screen', True, 'screen-1', 1, 0)
    assert result.set_source('webcam', True, 'camera-1', 1, 0)
    return result


def offer(value, source='screen', sequence=1, now=0, description='The final boss was defeated.'):
    return value.offer(source, f'observation-{sequence}', description, now,
        'screen-1' if source == 'screen' else 'camera-1', 1, now)


def test_first_filter_is_immediate_then_consume_once_and_wait_thirty_seconds():
    value = state()
    assert offer(value)
    first = value.begin('screen', 0, 1, HISTORY)
    assert first and value.busy and value.current(first, 0, activity=1)
    assert value.begin('webcam', 0, 1, HISTORY) is None
    assert value.finish(first)
    assert value.begin('screen', 0, 1, HISTORY) is None
    assert offer(value, sequence=2, now=29000)
    assert value.begin('screen', 29999, 1, HISTORY) is None
    second = value.begin('screen', 30000, 1, HISTORY)
    assert second and [entry.observation_id for entry in second.entries] == ['observation-2']


def test_screen_filter_consumption_preserves_camera_window():
    value = state()
    assert offer(value) and offer(value, 'webcam', description='A relevant celebration.')
    first = value.begin('screen', 0, 1, HISTORY)
    assert first.source == 'screen' and all('boss' in entry.description for entry in first.entries)
    assert value.finish(first)
    second = value.begin('webcam', 0, 1, HISTORY)
    assert second.source == 'webcam' and second.entries[0].description == 'A relevant celebration.'


def test_verified_duplicate_keeps_freshness_but_never_replays_consumed_description():
    value = state()
    assert offer(value)
    first = value.begin('screen', 0, 1, HISTORY)
    assert not offer(value, now=4000)
    assert value.current(first, 8000, activity=1)
    assert value.finish(first)
    assert not offer(value, now=30000)
    assert value.begin('screen', 30000, 1, HISTORY) is None
    assert not offer(value, now=30001, description='A different scene under the same ID.')


def test_retired_ticket_retains_owner_and_cannot_release_replacement():
    value = state()
    assert offer(value)
    first = value.begin('screen', 0, 1, HISTORY)
    assert value.cancel(first) and value.busy
    assert not value.current(first, 1, activity=1)
    assert value.set_source('screen', True, 'screen-2', 2, 1)
    assert value.offer('screen', 'new', 'New epoch.', 1, 'screen-2', 2, 1)
    assert value.begin('screen', 1, 2, HISTORY) is None
    assert not value.finish(replace(first)) and value.busy
    assert value.finish(first)
    second = value.begin('screen', 1, 2, HISTORY)
    assert second and not value.cancel(first) and not value.finish(first)
    assert value.current(second, 2, activity=2, session_id='screen-2', generation=2)


@pytest.mark.parametrize('change', ['activity', 'session', 'generation', 'expiry', 'future', 'clone'])
def test_current_rejects_retired_activity_capture_and_ticket_identity(change):
    value = state()
    offer(value)
    ticket = value.begin('screen', 0, 4, HISTORY)
    args = {'activity': 4}
    now = 0
    if change == 'activity':
        args['activity'] = 5
    elif change == 'session':
        args['session_id'] = 'other'
    elif change == 'generation':
        args['generation'] = 2
    elif change == 'expiry':
        now = 5001
    elif change == 'future':
        now = -1
    else:
        ticket = replace(ticket)
    assert not value.current(ticket, now, **args)


def test_old_stop_does_not_retire_new_source_but_matching_stop_does():
    value = state()
    offer(value)
    ticket = value.begin('screen', 0, 1, HISTORY)
    assert not value.set_source('screen', False, 'old-screen', 1, 1)
    assert value.current(ticket, 1, activity=1)
    assert value.set_source('screen', False, 'screen-1', 1, 1)
    assert not value.current(ticket, 1, activity=1) and value.busy
    assert value.finish(ticket)
    assert value.begin('screen', 1, 1, HISTORY) is None


@pytest.mark.parametrize('history', [(), ({'role': 'assistant', 'content': 'Invented user reply.'},),
    ({'role': 'user', 'content': '  '},)])
def test_no_actual_user_history_consumes_window_without_creating_ticket(history):
    value = state()
    offer(value)
    assert value.begin('screen', 0, 1, history) is None and not value.busy
    assert value.begin('screen', 0, 1, HISTORY) is None


def test_window_discards_old_entries_and_caps_memory_before_filter():
    value = state()
    for index in range(101):
        assert offer(value, sequence=index + 1, now=index, description='x' * 8192)
    ticket = value.begin('screen', 100, 1, HISTORY)
    assert len(ticket.entries) == 8 and sum(len(entry.description) for entry in ticket.entries) == 65536
    assert value.finish(ticket)
    assert offer(value, sequence=103, now=30101)
    ticket = value.begin('screen', 30101, 1, HISTORY)
    assert [entry.observation_id for entry in ticket.entries] == ['observation-103']


@pytest.mark.parametrize('invalid', ['expired', 'future', 'old_session', 'bool_generation', 'surrogate', 'control', 'oversize'])
def test_unadmitted_observations_cannot_enable_filter(invalid):
    value = state()
    args = ['screen', 'observation', 'Description.', 0, 'screen-1', 1, 0]
    if invalid == 'expired':
        args[-1] = 5001
    elif invalid == 'future':
        args[3] = 1
    elif invalid == 'old_session':
        args[4] = 'old'
    elif invalid == 'bool_generation':
        args[5] = True
    elif invalid == 'surrogate':
        args[2] = '\ud800'
    elif invalid == 'control':
        args[2] = 'private\0text'
    else:
        args[2] = 'x' * 8193
    assert not value.offer(*args)
    assert value.begin('screen', 0, 1, HISTORY) is None


def test_ticket_and_decision_private_strings_do_not_enter_repr():
    value = state()
    offer(value, description='PRIVATE_VISUAL_DESCRIPTION')
    ticket = value.begin('screen', 0, 1, ({'role': 'user', 'content': 'PRIVATE_USER_HISTORY'},))
    assert 'PRIVATE_' not in repr(ticket) and 'PRIVATE_' not in repr(ticket.entries)
    with pytest.raises(TypeError):
        ticket.history[0]['content'] = 'overwritten'


def test_strict_filter_normalizes_native_tone_and_sanitizes_inline_tags():
    result = parse_commentary(json.dumps({'action': 'COMMENT', 'relevant': True,
        'text': '[happy] What a finish!', 'emotion': 'kagum', 'speechEmotion': 'excited'}))
    assert result == {'action': 'COMMENT', 'text': 'What a finish!', 'emotion': 'kagum', 'speechEmotion': 'excited'}
    result = parse_commentary(json.dumps({'action': 'COMMENT', 'relevant': True,
        'text': 'A new comment.', 'emotion': 'invented', 'speechEmotion': 'invented'}))
    assert result['emotion'] == 'netral' and 'speechEmotion' not in result


@pytest.mark.parametrize('relevant', [False, None, 'true', 1])
def test_unproven_relevance_never_admits_comment(relevant):
    result = parse_commentary(json.dumps({'action': 'COMMENT', 'text': 'Look at unrelated clothing.', 'relevant': relevant}))
    assert result == {'action': 'SKIP', 'reason': 'not_relevant'}


@pytest.mark.parametrize('response', ['```json\n{"action":"SKIP"}\n```', '{"action":"skip"}',
    '{"action":"SKIP","action":"COMMENT"}', '{"action":"SKIP","reason":NaN}',
    '{"action":"COMMENT","relevant":true,"text":""}', '[]', '{}',
    '{"action":"COMMENT","relevant":true,"text":"' + 'x' * 1001 + '"}'])
def test_malformed_or_unbounded_filter_output_fails_closed(response):
    with pytest.raises(ProviderError) as result:
        parse_commentary(response)
    assert result.value.code == 'BAD_RESPONSE'


def test_exact_proposed_comment_cannot_be_replaced_with_provider_topic():
    result = parse_commentary('{"action":"COMMENT","relevant":true,"text":"Provider switched topic."}',
        proposed_comment='The exact admitted proposal.')
    assert result['text'] == 'The exact admitted proposal.'
    assert parse_commentary('{"action":"SKIP","reason":"PRIVATE_VENDOR_BODY"}') == {
        'action': 'SKIP', 'reason': 'filtered'}
