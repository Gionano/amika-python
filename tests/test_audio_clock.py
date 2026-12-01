import pytest

from amika.audio.clock import PlaybackClock, pause_frames


def test_last_silent_pause_requires_processed_frames_and_drain():
    clock = PlaybackClock()
    token = clock.begin(
        "turn", "speech", "segment", sample_rate=16000, voice_frames=16000, pause_after_ms=200
    )
    clock.generation_ended(token)
    clock.advance(token, 16000, drained=True)
    assert clock.voice_position_seconds == 1
    assert clock.acknowledge(token) is None
    clock.advance(token, 19200)
    assert clock.acknowledge(token) is None
    clock.advance(token, 19200, drained=True)
    assert clock.acknowledge(token).played
    assert clock.acknowledge(token) is None


def test_generation_finish_does_not_release_playback():
    clock = PlaybackClock()
    token = clock.begin("t", "s", "a", sample_rate=48000, voice_frames=4800)
    clock.generation_ended(token)
    assert clock.acknowledge(token) is None
    clock.advance(token, 4800)
    assert clock.acknowledge(token) is None
    clock.advance(token, 4800, drained=True)
    assert clock.acknowledge(token).played


@pytest.mark.parametrize(
    "reason,muted", [("typing", False), ("ptt", False), ("device_failed", False), ("mute", True)]
)
def test_takeover_fences_late_callbacks_even_with_reused_ids(reason, muted):
    clock = PlaybackClock()
    old = clock.begin("t", "s", "a", sample_rate=16000, voice_frames=1600)
    result = clock.invalidate(reason, muted=muted)
    assert not result.played
    assert result.reason == reason
    new = clock.begin("t", "s", "a", sample_rate=16000, voice_frames=1600)
    assert new != old
    assert not clock.advance(old, 1600, drained=True)
    assert not clock.generation_ended(old)
    assert clock.acknowledge(old) is None
    assert clock.current(new)


def test_animation_clock_excludes_leading_and_trailing_silence():
    clock = PlaybackClock()
    token = clock.begin(
        "t", "s", "a", sample_rate=1000, voice_frames=1000, pause_before_ms=200, pause_after_ms=200
    )
    clock.advance(token, 100)
    assert clock.voice_position_seconds == 0
    clock.advance(token, 700)
    assert clock.voice_position_seconds == 0.5
    clock.advance(token, 1400)
    assert clock.voice_position_seconds == 1
    with pytest.raises(ValueError):
        clock.advance(token, 1300)


def test_pause_limits_match_reference_and_nan_is_zero():
    assert pause_frames(-10, 16000) == 0
    assert pause_frames(200, 16000) == 3200
    assert pause_frames(900, 16000) == 6400
    assert pause_frames(float("nan"), 16000) == 0


def test_progressive_clock_grows_one_owner_and_requires_final_pause_and_drain():
    clock = PlaybackClock()
    token = clock.begin("t", "s", "a", sample_rate=1000, voice_frames=0,
                        pause_before_ms=50, pause_after_ms=100, progressive=True)
    assert not clock.generation_ended(token)
    assert clock.advance(token, 50) and clock.voice_position_seconds == 0
    assert clock.grow(token, 200)
    assert clock.advance(token, 250) and clock.voice_position_seconds == .2
    assert clock.acknowledge(token) is None
    with pytest.raises(ValueError):
        clock.advance(token, 251)
    with pytest.raises(ValueError):
        clock.advance(token, 250, drained=True)
    with pytest.raises(ValueError):
        clock.grow(token, 199)
    assert clock.grow(token, 500)
    assert clock.generation_ended(token)
    assert not clock.grow(token, 600)
    assert clock.advance(token, 550) and clock.voice_position_seconds == .5
    assert clock.acknowledge(token) is None
    assert clock.advance(token, 650, drained=True)
    assert clock.acknowledge(token).played


def test_progressive_growth_cannot_follow_mute_or_change_a_finite_owner():
    clock = PlaybackClock()
    progressive = clock.begin("t", "s", "a", sample_rate=1000, voice_frames=200, progressive=True)
    assert clock.invalidate("muted", muted=True).identity == progressive
    assert not clock.grow(progressive, 400)
    finite = clock.begin("t", "s", "a", sample_rate=1000, voice_frames=200)
    assert not clock.progressive
    assert not clock.grow(finite, 400)
    assert not clock.grow(progressive, 400)
    assert clock.voice_frames == 200 and clock.current(finite)
