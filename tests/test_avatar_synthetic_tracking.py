"""Deterministic simplex, gaze and speaking attenuation regressions."""

import math

import pytest

from amika.avatar.synthetic_tracking import SimplexNoise2D, SyntheticTracker, TrackingError


def test_simplex_permutation_matches_forward_shuffle_and_uses_255_draws():
    calls = []
    noise = SimplexNoise2D(lambda: calls.append(1) or .5)
    assert len(calls) == 255
    assert noise.permutation[:16] == (128, 0, 129, 2, 130, 4, 131, 6, 132, 8, 133, 10, 134, 12, 135, 14)
    assert noise.permutation[:256] == noise.permutation[256:]
    assert set(noise.permutation) == set(range(256))


@pytest.mark.parametrize("point, expected", [
    ((.15, 0), .5461631875679576),
    ((.12, 100), .5965701323369202),
    ((.1, 200), .6028898737772214),
    ((.08, 300), -.43624797155285505),
    ((.1, .2), .8437568804691012),
    ((-.1, -.2), -.8688388166062304),
    ((1, 1), .47710729560558235),
    ((0, 0), 0.),
])
def test_simplex_independently_computed_standard_algorithm_values(point, expected):
    assert SimplexNoise2D(lambda: .5)(*point) == pytest.approx(expected, abs=1e-13)


def test_injected_noise_gets_correlated_axis_coordinates_and_symmetric_brows():
    calls = []

    def noise(x, y):
        calls.append((x, y))
        return {0: .5, 100: -.25, 200: -.5, 300: .75}[y]

    tracker = SyntheticTracker(noise=noise, random_source=lambda: .5)
    pose = tracker.sample(.2)
    assert calls == [(pytest.approx(.03), 0), (pytest.approx(.024), 100),
                     (pytest.approx(.02), 200), (pytest.approx(.016), 300)]
    assert pose == {"headX": 1.5, "headY": -.5, "headZ": pytest.approx(.2),
                    "eyeX": 0, "eyeY": 0, "browL": .045, "browR": .045}


def test_speaking_scales_every_channel_point_three_while_gaze_clock_keeps_running():
    normal = SyntheticTracker(noise=lambda x, y: .5, random_source=lambda: .5)
    speaking = SyntheticTracker(noise=lambda x, y: .5, random_source=lambda: .5)
    normal.target_x = speaking.target_x = .25
    normal.target_y = speaking.target_y = -.15
    expected, actual = normal.sample(.2), speaking.sample(.2, True)
    for key in expected:
        assert actual[key] == pytest.approx(expected[key] * .3)
    assert speaking.eye_x == normal.eye_x
    assert speaking.time == normal.time


def test_glance_draw_order_interval_and_eye_easing():
    draws = iter((.2, .9, .1, .5))
    tracker = SyntheticTracker(noise=lambda x, y: 0, random_source=lambda: next(draws))
    tracker.next_glance = .1
    pose = tracker.sample(.1)
    assert tracker.target_x == pytest.approx(.2)
    assert tracker.target_y == pytest.approx(-.12)
    assert tracker.next_glance == 3.5
    assert pose["eyeX"] == pytest.approx(.2 * (1 - math.exp(-.5)))
    assert pose["eyeY"] == pytest.approx(-.12 * (1 - math.exp(-.5)))
    tracker.sample(.1)
    assert tracker.next_glance == pytest.approx(3.4)


def test_no_glance_uses_only_two_draws_and_gently_recenters_existing_gaze():
    draws = iter((.8, .5))
    tracker = SyntheticTracker(noise=lambda x, y: 0, random_source=lambda: next(draws))
    tracker.eye_x, tracker.eye_y = .2, -.1
    tracker.next_glance = .01
    pose = tracker.sample(.1)
    assert tracker.target_x == tracker.target_y == 0
    assert tracker.next_glance == 3.5
    assert 0 < pose["eyeX"] < .2
    assert -.1 < pose["eyeY"] < 0


def test_default_two_second_glance_delay_and_reset_preserves_noise_field():
    calls = []
    tracker = SyntheticTracker(noise=lambda x, y: .5, random_source=lambda: calls.append(1) or .5)
    for _ in range(7):
        tracker.sample(.25)
    assert calls == []
    tracker.sample(.25)
    assert calls == [1, 1]
    chosen_noise = tracker.noise
    tracker.reset()
    assert tracker.time == 0
    assert tracker.next_glance == 2
    assert tracker.last_outputs == {}
    assert tracker.noise is chosen_noise


def test_option_clamps_and_interval_order_match_authored_tuning_limits():
    tracker = SyntheticTracker(noise=lambda x, y: 1, random_source=lambda: .5,
                               options={"headRangeX": 100, "headRangeY": -1,
                                        "eyeSaccadeMin": 8, "eyeSaccadeMax": 2})
    tracker.next_glance = 0
    result = tracker.sample(.1)
    assert result["headX"] == 6
    assert result["headY"] == 0
    assert tracker.next_glance == 8


def test_zero_delta_keeps_clock_pose_and_positive_glance_countdown():
    tracker = SyntheticTracker(noise=lambda x, y: 0, random_source=lambda: .5)
    tracker.target_x, tracker.eye_x = .2, .1
    assert tracker.sample(0)["eyeX"] == .1
    assert tracker.time == 0
    assert tracker.next_glance == 2


def test_output_copy_does_not_change_tracker_last_outputs():
    tracker = SyntheticTracker(noise=lambda x, y: .5)
    result = tracker.sample(.1)
    result["headX"] = 500
    assert tracker.last_outputs["headX"] == 1.5


@pytest.mark.parametrize("delta", [math.nan, math.inf, -.1, .251, True, "1", 10**400])
def test_invalid_delta_rejects_without_advancing_state(delta):
    tracker = SyntheticTracker(noise=lambda x, y: 0)
    with pytest.raises(TrackingError):
        tracker.sample(delta)
    assert tracker.time == 0
    assert tracker.next_glance == 2


@pytest.mark.parametrize("value", [math.nan, math.inf, -.1, 1, True, "1"])
def test_invalid_random_source_rejects_permutation_before_publication(value):
    with pytest.raises(TrackingError):
        SimplexNoise2D(lambda: value)


def test_bad_noise_or_options_never_commits_partial_gaze_or_clock():
    tracker = SyntheticTracker(noise=lambda x, y: math.nan, random_source=lambda: .5)
    tracker.next_glance = 0
    with pytest.raises(TrackingError):
        tracker.sample(.1)
    assert tracker.time == 0
    assert tracker.next_glance == 0
    assert tracker.eye_x == tracker.eye_y == 0
    with pytest.raises(TrackingError):
        tracker.sample(.1, options={"unknown": 1})
    assert tracker.time == 0


@pytest.mark.parametrize("point", [(math.nan, 0), (0, math.inf), (1e9 + 1, 0), (True, 0)])
def test_noise_coordinate_budget_rejects_unbounded_or_invalid_coordinates(point):
    with pytest.raises(TrackingError):
        SimplexNoise2D(lambda: .5)(*point)
