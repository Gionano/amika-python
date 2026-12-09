from copy import deepcopy

import pytest

from amika.avatar.playback_events import PlaybackEventMirror
from amika.avatar.speech_motion import SpeechMotionController
from amika.ui.scene_trial_benchmark import SceneTrialBenchmark, compare_scene_trials


class Clock:
    now = 0.

    def __call__(self):
        return self.now


def test_presentation_windows_use_frame_ids_and_emission_timestamps():
    clock = Clock()
    reports = []
    trial = SceneTrialBenchmark("qt-quick", lambda event: True, 1, reports.append,
                               warmup_seconds=1, measure_seconds=1, clock=clock)
    trial.set_renderer({"renderer": "test GPU"})
    size = (1200, 800)

    trial.observe(1, size, timestamp=0.)
    trial.observe(2, size, timestamp=.99)
    trial.observe(2, size, timestamp=1.)
    trial.observe(3, size, timestamp=1.01)
    trial.observe(4, size, timestamp=1.03)
    trial.observe(5, size, timestamp=1.09)
    clock.now = 2.02
    trial.tick()
    trial.observe(6, size, timestamp=1.99)
    trial.observe(7, size, timestamp=2.)
    clock.now = 2.06
    trial.tick()
    assert not reports

    trial.observe(8, size, timestamp=3.10)
    trial.observe(9, size, timestamp=3.12)
    clock.now = 4.12
    trial.tick()

    report, = reports
    assert report["failure"] is None
    assert report["renderer"] == {"renderer": "test GPU"}
    idle = report["workloads"]["idle"]
    assert idle["complete"]
    assert idle["observation_s"] == 1.
    assert idle["presented_frames"] == 4
    assert idle["fps"] == 4.
    assert idle["interval_p50_ms"] == pytest.approx(60)
    assert idle["interval_p95_ms"] == pytest.approx(900)
    assert idle["interval_p99_ms"] == pytest.approx(900)
    assert idle["gaps_over_25_ms"] == 2
    assert idle["leading_gap_ms"] == pytest.approx(10)
    assert idle["trailing_gap_ms"] == pytest.approx(10)
    assert idle["framebuffer_sizes"] == [[1200, 800]]
    assert report["workloads"]["speaking"]["presented_frames"] == 2
    assert trial.finish("closed") is report
    assert len(reports) == 1


def test_fixture_delivers_consumed_lip_sync_and_cleans_up_on_foreground_loss():
    clock = Clock()
    reports, events = [], []
    mirror = PlaybackEventMirror(SpeechMotionController(random_source=lambda: .5), model_session=7)

    def play(event):
        events.append(event)
        return mirror.handle(event, wall_time=clock())

    trial = SceneTrialBenchmark("widgets", play, 7, reports.append, warmup_seconds=0,
                               measure_seconds=3, clock=clock)
    trial.observe(1, (690, 1024))
    clock.now = 1.
    trial.observe(2, (690, 1024))
    assert not events

    clock.now = 3.06
    trial.tick()
    trial.tick()
    start = mirror.sample(wall_time=clock())
    assert not start.speaking and start.mouth_level == 0.
    clock.now = 3.26
    trial.tick()
    during = mirror.sample(wall_time=clock())
    assert during.speaking and during.mouth_level > .5 and during.emotion == "senang"
    clock.now = 5.60
    trial.tick()
    drained = [event for event in events if event.operation == "finish"]
    assert len(drained) == 1 and drained[0].played and drained[0].clock.drained
    assert mirror.identity != drained[0].identity

    trial.finish("foreground_lost")
    assert mirror.identity is None
    assert events[-1].operation == "finish" and not events[-1].played
    assert [event.sequence for event in events] == list(range(1, len(events) + 1))
    report, = reports
    assert report["failure"] == "foreground_lost"
    assert report["workloads"]["idle"]["complete"]
    assert not report["workloads"]["speaking"]["complete"]
    assert report["workloads"]["speaking"]["observation_s"] == pytest.approx(2.54)
    assert report["workloads"]["speaking"]["fixture_segments_played"] == 1
    assert report["workloads"]["speaking"]["fixture_voiced_positions"] == 1


def test_rejected_fixture_event_finishes_the_trial():
    clock = Clock()
    reports = []
    trial = SceneTrialBenchmark("widgets", lambda event: False, 1, reports.append,
                               warmup_seconds=0, measure_seconds=1, clock=clock)
    trial.observe(1, (690, 1024))
    clock.now = 1.06
    trial.tick()
    trial.tick()
    assert reports[0]["failure"] == "fixture_playback_failed"
    assert not reports[0]["workloads"]["speaking"]["complete"]


def test_render_thread_swaps_cannot_replace_speaking_fixture_progress():
    clock = Clock()
    reports = []
    trial = SceneTrialBenchmark("qt-quick", lambda event: True, 1, reports.append,
                               warmup_seconds=0, measure_seconds=3, clock=clock)
    size = (1200, 800)
    trial.observe(1, size, timestamp=0.)
    trial.observe(2, size, timestamp=1.)
    clock.now = 3.06
    trial.tick()

    clock.now = 6.12
    trial.observe(3, size, timestamp=3.4)
    trial.observe(4, size, timestamp=5.2)
    trial.tick()

    report, = reports
    assert report["failure"] == "fixture_playback_failed"
    speaking = report["workloads"]["speaking"]
    assert speaking["presented_frames"] == 2
    assert speaking["fixture_voiced_positions"] == 0
    assert not speaking["complete"]


def _reports(presenter, framebuffer_size, p95s, *, gaps):
    return [{
        "presenter": presenter,
        "renderer": {"renderer": "test GPU"},
        "environment": {"physical_pane_size": [1200, 800], "dpr": 1.25, "cap": 60},
        "failure": None,
        "workloads": {
            name: {"complete": True, "observation_s": 30., "presented_frames": 1800,
                   "fps": 60., "framebuffer_sizes": [list(framebuffer_size)],
                   "interval_p95_ms": p95, "interval_p99_ms": p95 + 2,
                   "gaps_over_25_ms": gaps}
            for name, p95 in zip(("idle", "speaking"), p95s)
        },
    } for _ in range(3)]


def test_comparison_accepts_native_size_and_checks_improvement_and_fps():
    widgets = _reports("widgets", (690, 1024), (20, 25), gaps=4)
    quick = _reports("qt-quick", (1200, 800), (19, 20), gaps=3)
    result = compare_scene_trials(widgets, quick)
    assert result["passed"] and result["mode"] == "improvement"
    assert result["slower_workload"] == "speaking"
    assert result["p95_improvement_percent"] == pytest.approx(20)

    quick[0]["workloads"]["idle"]["fps"] = 57.99
    quick[0]["workloads"]["idle"]["gaps_over_25_ms"] = 8
    result = compare_scene_trials(widgets, quick)
    assert result["failures"] == ["idle_fps_below_58", "idle_slow_gaps_increased"]


def test_stable_comparison_requires_matching_viewports_and_complete_runs():
    widgets = _reports("widgets", (690, 1024), (17.8, 18), gaps=0)
    quick = _reports("qt-quick", (1200, 800), (17.1, 17.5), gaps=0)
    result = compare_scene_trials(widgets, quick)
    assert result["passed"] and result["mode"] == "stable"

    varied = deepcopy(quick)
    varied[0]["environment"]["dpr"] = 1.5
    assert compare_scene_trials(widgets, varied)["failures"] == ["incomplete_or_unmatched_trials"]
    quick[0]["workloads"]["idle"]["complete"] = False
    assert compare_scene_trials(widgets, quick)["failures"] == ["incomplete_or_unmatched_trials"]
    assert compare_scene_trials(widgets[:2], quick)["failures"] == ["three_pairs_required"]
