"""Native reflection policy with deterministic clocks and no provider/device I/O."""

from dataclasses import FrozenInstanceError, replace
import json
import math

import pytest

from amika.conversation.proactive import Attempt, MAX_UNANSWERED, ProactiveConversation


AVAILABLE = {'reflection': True, 'llm': True, 'tts': True}


def policy(*, enabled=True, ready=True, delay=30):
    value = ProactiveConversation(enabled=enabled, delay_seconds=delay)
    value.register('chat', 0, audio_ready=ready)
    value.update_session('chat', available=AVAILABLE)
    return value


def speak(value, now=30, topic='A new topic', cue='Ask a fresh natural question.'):
    attempt = value.begin(now)
    assert attempt is not None
    assert value.apply_decision(attempt, {'action': 'SPEAK', 'topic': topic, 'cue': cue}, now) == 'SPEAK'
    assert value.attach_speech(attempt, f'turn-{attempt.attempt_id}', f'speech-{attempt.attempt_id}')
    return attempt


def complete(value, attempt, now, *, played=True, has_audio=True, reason=None):
    return value.playback_completed(attempt.session_id, now, f'turn-{attempt.attempt_id}',
        f'speech-{attempt.attempt_id}', origin='proactive', played=played, has_audio=has_audio, reason=reason)


def test_default_and_explicit_locked_audio_never_arm_from_user_activity():
    value = ProactiveConversation()
    value.register('chat', 0)
    value.update_session('chat', available=AVAILABLE)
    value.user_activity('chat', 1)
    assert value.begin(120) is None
    assert value.status('chat', 120)['status'] == 'disabled'
    value.set_enabled(True, 120)
    assert value.begin(180) is None
    assert value.status('chat', 180)['reason'] == 'audio_not_ready'


def test_readiness_arms_empty_conversation_at_default_thirty_seconds():
    value = policy(ready=False)
    value.set_ready('chat', True, 10)
    assert value.delay_seconds == 30
    assert value.begin(39.999) is None
    attempt = value.begin(40)
    assert attempt.reason == 'idle' and attempt.quiet_seconds == 30 and attempt.request == ''
    assert value.status('chat', 40)['decisionTimeoutMs'] == 30000


def test_duplicate_ready_and_busy_updates_do_not_restart_quiet_timer():
    value = policy()
    value.set_ready('chat', True, 10)
    value.update_session('chat', busy=False, available=AVAILABLE)
    assert value.status('chat', 20)['remainingMs'] == 10000
    assert value.begin(30) is not None


def test_generation_end_waits_for_final_actual_playback_before_new_quiet_interval():
    value = policy()
    attempt = speak(value)
    assert value.finish_generation(attempt)
    assert value.status('chat', 120)['status'] == 'speaking'
    assert value.begin(120) is None
    assert complete(value, attempt, 120)
    assert value.active_attempt is None
    assert value.begin(149.999) is None
    assert value.begin(150) is not None


def test_early_ack_before_generation_finish_keeps_owner_without_wedge():
    value = policy()
    attempt = speak(value)
    assert complete(value, attempt, 31)
    assert value.current(attempt) and value.status('chat', 31)['unanswered'] == 1
    assert value.begin(100) is None
    assert value.finish_generation(attempt)
    assert value.active_attempt is None
    assert value.begin(100) is not None


def test_two_successfully_played_unanswered_turns_pause_until_actual_user_activity():
    value = policy()
    for now, topic in ((30, 'First fresh topic'), (61, 'Second different topic')):
        attempt = speak(value, now, topic)
        value.finish_generation(attempt)
        assert complete(value, attempt, now + 1)
    assert MAX_UNANSWERED == 2
    assert value.status('chat', 120)['reason'] == 'unanswered_limit'
    assert value.begin(600) is None
    value.user_activity('chat', 600)
    assert value.status('chat', 600)['unanswered'] == 0
    assert value.begin(630) is not None


@pytest.mark.parametrize('played,audio,reason,expected', [(False, True, 'cancelled', 'awaiting_activity'),
    (False, False, 'tts_failed', 'no_audio'), (True, False, None, 'no_audio'),
    (False, True, 'timeout', 'playback_timeout')])
def test_failed_or_unheard_proactive_audio_never_counts_or_restarts_loop(played, audio, reason, expected):
    value = policy()
    attempt = speak(value)
    value.finish_generation(attempt)
    assert complete(value, attempt, 31, played=played, has_audio=audio, reason=reason)
    assert value.status('chat', 31)['unanswered'] == 0
    assert value.status('chat', 31)['reason'] == expected
    assert value.begin(500) is None


def test_duplicate_playback_id_is_not_recounted_or_a_new_quiet_start():
    value = policy()
    attempt = speak(value)
    value.finish_generation(attempt)
    assert complete(value, attempt, 31)
    assert not complete(value, attempt, 500)
    assert value.status('chat', 41)['quietForMs'] == 10000
    assert value.status('chat', 41)['unanswered'] == 1


def test_stale_cancelled_proactive_receipt_cannot_count_or_rearm_new_user_sequence():
    value = policy()
    attempt = speak(value)
    value.user_activity('chat', 31, active=True)
    assert not value.current(attempt)
    assert not complete(value, attempt, 32)
    assert value.status('chat', 32)['unanswered'] == 0
    assert value.status('chat', 32)['reason'] == 'user_input'


@pytest.mark.parametrize('field,value', [('turn_id', 'wrong'), ('speech_id', 'wrong')])
def test_proactive_receipt_must_match_attached_speech_owner(field, value):
    scheduler = policy()
    attempt = speak(scheduler)
    identities = {'turn_id': f'turn-{attempt.attempt_id}', 'speech_id': f'speech-{attempt.attempt_id}'}
    identities[field] = value
    assert not scheduler.playback_completed('chat', 31, **identities, origin='proactive', played=True, has_audio=True)
    assert scheduler.status('chat', 31)['unanswered'] == 0
    assert scheduler.current(attempt)


def test_unowned_visual_receipt_cannot_reset_quiet_or_interrupt_an_owned_decision():
    value = policy()
    attempt = value.begin(30)
    assert not value.playback_completed('chat', 38, 'vision-turn', 'vision-speech',
        origin='vision', played=True, has_audio=True)
    assert value.apply_decision(attempt, {'action': 'SPEAK', 'topic': 'Owned topic'}, 38) == 'SPEAK'
    assert value.active_attempt is attempt
    assert value.status('chat', 38)['unanswered'] == 0


@pytest.mark.parametrize('fields,expected', [(('hint',), ('', ('Keep plan',))),
    (('plan',), ('Keep hint', ())), ((), ('Keep hint', ('Keep plan',))),
    (('hint', 'plan'), ('', ()))])
def test_selective_guidance_retirement_preserves_unrelated_fields_and_activity(fields, expected):
    value = policy()
    state = value.sessions['chat']
    state.hint, state.plan, state.unanswered = 'Keep hint', ('Keep plan',), 1
    before = state.sequence, state.last_activity
    assert value.clear_guidance('chat', fields=fields)
    assert (state.hint, state.plan) == expected
    assert (state.sequence, state.last_activity) == before and state.unanswered == 1
    assert not value.clear_guidance('unknown', fields=fields)


@pytest.mark.parametrize('fields', [None, 'hint', ['hint'], ('unknown',), ('hint', 'hint'),
    (1,), ('hint', 'plan', 'hint')])
def test_selective_guidance_retirement_rejects_invalid_field_selection_before_mutation(fields):
    value = policy()
    state = value.sessions['chat']
    state.hint, state.plan = 'Keep hint', ('Keep plan',)
    with pytest.raises(ValueError):
        value.clear_guidance('chat', fields=fields)
    assert (state.hint, state.plan) == ('Keep hint', ('Keep plan',))


def test_all_busy_sessions_block_latest_ready_session_and_late_conflicts_retry_once_clear():
    value = policy()
    value.register('other', 1, audio_ready=True)
    value.update_session('other', available=AVAILABLE)
    value.update_session('chat', busy=True)
    assert value.latest_session == 'other'
    assert value.begin(31) is None
    assert value.status('other', 31)['reason'] == 'conversation_busy'
    value.update_session('chat', busy=False)
    attempt = value.begin(31)
    value.update_session('chat', busy=True)
    assert value.apply_decision(attempt, {'action': 'SPEAK', 'topic': 'Obsolete topic'}, 31) == 'WAIT'
    value.update_session('chat', busy=False)
    assert value.begin(31) is not None


def test_user_session_takeover_and_audio_lock_cancel_late_decisions():
    value = policy()
    first = value.begin(30)
    value.register('other', 30, audio_ready=True)
    value.update_session('other', available=AVAILABLE)
    assert value.apply_decision(first, {'action': 'SPEAK', 'topic': 'Old topic'}, 60) == 'CANCELLED'
    second = value.begin(60)
    value.set_ready('other', False, 60)
    assert value.latest_session == 'chat'
    assert value.apply_decision(second, {'action': 'GUIDE', 'hint': 'Obsolete hint'}, 60) == 'CANCELLED'
    assert value.guidance('other')['hint'] == ''


@pytest.mark.parametrize('slot', ['reflection', 'llm', 'tts'])
def test_unavailable_required_slots_block_without_spending_attempt(slot):
    value = policy()
    value.update_session('chat', available={**AVAILABLE, slot: False})
    assert value.begin(30) is None
    assert value.status('chat', 30)['reason'] == 'unavailable_' + slot
    value.update_session('chat', available=AVAILABLE)
    assert value.begin(30) is not None


def test_skip_is_once_per_quiet_activity_and_no_private_data_in_status_or_attempt_repr():
    value = policy()
    attempt = value.begin(30)
    assert value.apply_decision(attempt, {'action': 'SKIP'}, 30) == 'SKIP'
    assert value.begin(600) is None
    assert value.status('chat', 600)['status'] == 'skipped'
    value.user_activity('chat', 600)
    value.playback_completed('chat', 601, 'turn', 'speech', played=True, has_audio=True)
    assert value.request_reflection('chat', 'Private secret guidance', 'turn', 'speech')
    reflection = value.begin(601)
    assert reflection.request == 'Private secret guidance'
    assert 'Private' not in repr(reflection)
    assert 'Private' not in json.dumps(dict(value.status('chat', 601)))
    with pytest.raises(FrozenInstanceError):
        reflection.request = 'mutated'


def test_requested_reflection_waits_for_matching_audio_and_is_immediate_after_drain():
    value = policy()
    assert value.request_reflection('chat', 'Continue the unfinished point.', 'turn', 'speech')
    assert value.begin(100) is None
    assert value.playback_completed('chat', 100, 'turn', 'speech', played=True, has_audio=True)
    attempt = value.begin(100)
    assert attempt.reason == 'reflection' and attempt.quiet_seconds == 0
    assert not value.request_reflection('chat', 'Repeated request', 'turn', 'speech')


def test_fast_audio_ack_then_request_preserves_turn_and_sequence_fencing():
    value = policy()
    value.playback_completed('chat', 1, 'turn', 'speech', played=True, has_audio=True)
    assert not value.request_reflection('chat', 'Wrong owner', 'other-turn', 'speech')
    assert value.request_reflection('chat', 'Valid request', 'turn', 'speech')
    value.user_activity('chat', 2)
    assert value.status('chat', 2)['reflectionPending'] is False
    assert not value.request_reflection('chat', 'Obsolete sequence', 'turn', 'speech')


@pytest.mark.parametrize('played,audio', [(False, True), (True, False), (False, False)])
def test_unplayed_voice_rejects_pending_or_late_requested_reflection(played, audio):
    value = policy()
    assert value.request_reflection('chat', 'Never speak this.', 'turn', 'speech')
    value.playback_completed('chat', 1, 'turn', 'speech', played=played, has_audio=audio)
    assert value.status('chat', 1)['reflectionPending'] is False
    assert not value.request_reflection('chat', 'Late request', 'turn', 'speech')


def test_guidance_is_private_consumable_hint_and_persistent_plan_with_explicit_clear():
    value = policy()
    first = value.begin(30)
    assert value.apply_decision(first, {'action': 'GUIDE', 'hint': 'Private direction', 'plan': ['First', 'Second']}, 30) == 'GUIDE'
    assert value.guidance('chat', consume=True)['hint'] == 'Private direction'
    assert value.guidance('chat')['hint'] == ''
    assert value.guidance('chat')['plan'] == ('First', 'Second')
    value.user_activity('chat', 31)
    second = value.begin(61)
    value.apply_decision(second, {'action': 'GUIDE', 'hint': 'Another hint'}, 61)
    assert value.guidance('chat')['plan'] == ('First', 'Second')
    value.user_activity('chat', 62)
    third = value.begin(92)
    assert value.apply_decision(third, {'action': 'GUIDE', 'plan': []}, 92) == 'GUIDE'
    assert value.guidance('chat')['plan'] == ()
    assert value.status('chat', 92)['hasHint'] and not value.status('chat', 92)['hasPlan']
    with pytest.raises(TypeError):
        value.guidance('chat')['hint'] = 'overwritten'


def test_duplicate_topics_and_recent_spoken_answers_skip_instead_of_repeat():
    value = policy()
    first = speak(value, topic='Ｒｅｓｅｐ makan malam baru')
    value.finish_generation(first)
    complete(value, first, 31)
    second = value.begin(61)
    assert value.apply_decision(second, {'action': 'SPEAK', 'topic': 'Resep makan malam baru!'}, 61) == 'SKIP'
    assert value.status('chat', 61)['reason'] == 'duplicate_topic'
    value.user_activity('chat', 62)
    third = value.begin(92)
    assert value.apply_decision(third, {'action': 'SPEAK', 'topic': 'Completed explanation'}, 92,
        recent_speech=['Completed explanation.']) == 'SKIP'


def test_requested_guide_does_not_spend_idle_attempt_and_new_requested_speech_waits_audio():
    value = policy()
    value.playback_completed('chat', 1, 'ordinary-turn', 'ordinary-speech', played=True, has_audio=True)
    value.request_reflection('chat', 'Private reflection', 'ordinary-turn', 'ordinary-speech')
    first = value.begin(1)
    assert value.apply_decision(first, {'action': 'GUIDE', 'plan': ['Leave space.']}, 1) == 'GUIDE'
    assert value.begin(30.999) is None
    assert value.begin(31) is not None


def test_failure_or_missing_audio_during_requested_speech_stops_automatic_loop():
    value = policy()
    value.playback_completed('chat', 1, 'ordinary-turn', 'ordinary-speech', played=True, has_audio=True)
    value.request_reflection('chat', 'Private reflection', 'ordinary-turn', 'ordinary-speech')
    first = value.begin(1)
    assert value.apply_decision(first, {'action': 'SPEAK', 'topic': 'New contribution'}, 1) == 'SPEAK'
    assert not value.finish_generation(first)
    assert value.status('chat', 1)['reason'] == 'no_audio'
    assert value.begin(500) is None


@pytest.mark.parametrize('transition', ['disabled', 'disconnected', 'audio_locked'])
def test_disable_disconnect_and_readiness_loss_retire_speaking_owner(transition):
    value = policy()
    attempt = speak(value)
    value.finish_generation(attempt)
    if transition == 'disabled':
        value.set_enabled(False, 31)
    elif transition == 'disconnected':
        value.unregister('chat')
    else:
        value.set_ready('chat', False, 31)
    assert not value.current(attempt)
    assert not complete(value, attempt, 32)


def test_fabricated_equal_attempt_and_duplicate_decision_cannot_replace_owner():
    value = policy()
    attempt = value.begin(30)
    assert type(attempt) is Attempt
    assert not value.current(replace(attempt))
    assert value.apply_decision(replace(attempt), {'action': 'SPEAK', 'topic': 'Fabricated'}, 30) == 'CANCELLED'
    assert value.current(attempt)
    assert value.apply_decision(attempt, {'action': 'SPEAK', 'topic': 'Valid'}, 30) == 'SPEAK'
    assert value.apply_decision(attempt, {'action': 'GUIDE', 'hint': 'Late'}, 30) == 'CANCELLED'
    assert value.guidance('chat')['hint'] == ''


def test_failed_decision_reports_safe_code_and_waits_new_activity():
    value = policy()
    attempt = value.begin(30)
    assert value.fail(attempt, 'decision_timeout')
    assert value.status('chat', 30)['reason'] == 'decision_timeout'
    assert value.begin(600) is None
    value.user_activity('chat', 600)
    other = value.begin(630)
    value.fail(other, 'private vendor body secret')
    assert value.status('chat', 630)['reason'] == 'provider_error'


def test_completed_reflection_receipts_and_recent_topics_are_bounded():
    value = policy()
    for index in range(20):
        value.user_activity('chat', index * 40)
        value.playback_completed('chat', index * 40 + 1, f'turn-{index}', f'speech-{index}', played=True, has_audio=True)
        assert value.request_reflection('chat', 'A private request', f'turn-{index}', f'speech-{index}')
        value.cancel('chat')
    state = value.sessions['chat']
    assert len(state.completed) == len(state.reflection_requests) == 16
    for index in range(10):
        now = 1000 + index * 40
        value.user_activity('chat', now)
        attempt = speak(value, now + 30, topic=f'Unique topic {index}')
        value.finish_generation(attempt)
        assert complete(value, attempt, now + 31)
    assert len(value.topics('chat')) == 8 and value.topics('chat')[0] == 'Unique topic 2'


@pytest.mark.parametrize('delay,expected', [(0, 10), (5000, 3600), ('40', 40), (math.nan, 30),
    (math.inf, 30), (None, 30), ('bad', 30), (True, 30)])
def test_delay_preserves_clamp_and_default_bounds(delay, expected):
    assert policy(delay=delay).delay_seconds == expected


@pytest.mark.parametrize('now', [True, math.nan, math.inf, -1, '30', 10**1000])
def test_invalid_monotonic_time_is_rejected_without_creating_attempt(now):
    value = policy()
    with pytest.raises(ValueError):
        value.begin(now)
    assert value.active_attempt is None


def test_session_capacity_and_provider_snapshot_admission_are_bounded():
    value = ProactiveConversation(max_sessions=1)
    value.register('chat', 0)
    with pytest.raises(ValueError):
        value.register('extra', 0)
    assert not value.update_session('chat', available={'reflection': True})
    assert not value.update_session('chat', available={**AVAILABLE, 'tts': 1})
    assert not value.set_ready('chat', 1, 0)
    assert not value.update_session('chat', busy=1)
    assert not value.playback_completed('chat', 1, 'turn', 'speech', played=1, has_audio=True)
