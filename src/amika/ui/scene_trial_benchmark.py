"""Compare native scene presenters with fixed timing and fixture playback."""

from math import ceil, isfinite
from statistics import median
from time import perf_counter

from amika.audio.clock import PlaybackClock
from amika.avatar.playback_events import playback_event


WORKLOADS = ("idle", "speaking")
WARMUP_SECONDS = 5.0
MEASURE_SECONDS = 30.0
# A Quick swap is timestamped on the emitting thread and delivered to the GUI.
_DISPATCH_GRACE_SECONDS = .05
_SLOW_INTERVAL_MS = 25
_SAMPLE_RATE = 24_000
_POSITION_STEP = 480
_VOICE_FRAMES = 55_200
_PAUSE_MS = 100
_CLIP_FRAMES = _VOICE_FRAMES + 2 * (_SAMPLE_RATE * _PAUSE_MS // 1000)
_EMOTIONS = ("senang", "penasaran", "netral")
_SYLLABLE = (0., .08, .3, .63, .91, .76, .5, .36, .69, .83, .6, .24, .08, 0., 0.)
_RHYTHM = {
    "step": _POSITION_STEP / _SAMPLE_RATE,
    "envelope": (_SYLLABLE * 8)[:_VOICE_FRAMES // _POSITION_STEP],
    "events": tuple({"time": time, "kind": "accent", "strength": .78}
                    for time in (.18, .64, 1.12, 1.68, 2.12)),
}


class _SpeechFixture:
    """Advance a deterministic consumed-PCM clock through the real avatar relay."""

    def __init__(self, session_id, sink):
        self.session_id = session_id
        self.sink = sink
        self.clock = PlaybackClock()
        self.sequence = 0
        self.clip_index = None
        self.clip_voiced = False
        self.played_segments = 0
        self.voiced_positions = 0

    def _send(self, operation, identity, **fields):
        self.sequence += 1
        event = playback_event(operation, self.clock, identity,
                               model_session=self.session_id, sequence=self.sequence, **fields)
        if self.sink(event) is False:
            raise RuntimeError("The avatar rejected the trial playback event.")

    def update(self, elapsed, *, ending=False):
        index, offset = divmod(round(elapsed * _SAMPLE_RATE), _CLIP_FRAMES)
        identity = self.clock.identity
        if identity is not None and index != self.clip_index:
            if index != self.clip_index + 1 or not self.clip_voiced:
                raise RuntimeError("The trial missed a speaking fixture segment.")
            self.clock.advance(identity, self.clock.total_frames, drained=True)
            self._send("position", identity)
            self._send("finish", identity, result=self.clock.acknowledge(identity))
            self.played_segments += 1
            identity = None
        if identity is None:
            if ending:
                return
            identity = self.clock.begin(
                "scene-trial", "fixture-speech", f"clip-{index}", sample_rate=_SAMPLE_RATE,
                voice_frames=_VOICE_FRAMES, pause_before_ms=_PAUSE_MS, pause_after_ms=_PAUSE_MS,
            )
            self.clip_index = index
            self.clip_voiced = False
            self.clock.generation_ended(identity)
            emotion = _EMOTIONS[index % len(_EMOTIONS)]
            self._send("begin", identity, cue={"emotion": emotion, "rhythm": _RHYTHM})
        position = offset // _POSITION_STEP * _POSITION_STEP
        if position > self.clock.processed_frames:
            self.clock.advance(identity, position)
            self._send("position", identity)
            if self.clock.before_frames < position < self.clock.before_frames + _VOICE_FRAMES:
                self.clip_voiced = True
                self.voiced_positions += 1

    def stop(self):
        if self.clock.identity is not None:
            result = self.clock.invalidate("scene_trial_ended")
            self._send("finish", result.identity, result=result)


class _FrameWindow:
    def __init__(self, start, duration):
        self.start = start
        self.duration = duration
        self.end = start + duration
        self.times = []
        self.framebuffer_sizes = set()

    def observe(self, timestamp, framebuffer_size):
        if self.start <= timestamp < self.end:
            self.times.append(timestamp)
            self.framebuffer_sizes.add(framebuffer_size)

    def report(self, now, *, complete):
        observed = self.duration if complete else max(0., min(self.duration, now - self.start))
        count = len(self.times)
        intervals = sorted((b - a) * 1000 for a, b in zip(self.times, self.times[1:]))
        return {
            "complete": complete,
            "observation_s": round(observed, 4),
            "presented_frames": count,
            "fps": count / observed if observed else None,
            "interval_p50_ms": median(intervals) if intervals else None,
            "interval_p95_ms": intervals[ceil(.95 * len(intervals)) - 1] if intervals else None,
            "interval_p99_ms": intervals[ceil(.99 * len(intervals)) - 1] if intervals else None,
            "gaps_over_25_ms": sum(value > _SLOW_INTERVAL_MS for value in intervals),
            "framebuffer_sizes": [list(size) for size in sorted(self.framebuffer_sizes)],
            "leading_gap_ms": (self.times[0] - self.start) * 1000 if count else None,
            "trailing_gap_ms": max(0., observed - (self.times[-1] - self.start)) * 1000
            if count else None,
        }


class SceneTrialBenchmark:
    """Measure presentation proxies against fixed windows on the GUI thread."""

    def __init__(self, presenter, playback_sink, session_id, on_complete, *,
                 warmup_seconds=WARMUP_SECONDS, measure_seconds=MEASURE_SECONDS,
                 clock=perf_counter):
        if not (isfinite(warmup_seconds) and warmup_seconds >= 0
                and isfinite(measure_seconds) and measure_seconds > 0):
            raise ValueError("The scene trial requires finite timing windows.")
        self.presenter = presenter
        self._playback = _SpeechFixture(session_id, playback_sink)
        self._on_complete = on_complete
        self._warmup_seconds = warmup_seconds
        self._measure_seconds = measure_seconds
        self._clock = clock
        self._renderer = None
        self._workloads = {}
        self._phase = "idle"
        self._started = None
        self._window = None
        self._last_sequence = 0
        self._last_timestamp = None
        self.result = None

    def set_renderer(self, renderer_info):
        self._renderer = dict(renderer_info)

    def _start(self, now):
        self._started = now
        self._window = _FrameWindow(now + self._warmup_seconds, self._measure_seconds)

    def observe(self, frame_sequence, framebuffer_size, *, timestamp=None):
        """Count forward-moving frame IDs from Widgets paint or Quick frameSwapped."""
        if self.result is not None or frame_sequence <= self._last_sequence:
            return
        size = tuple(framebuffer_size)
        if len(size) != 2 or any(type(side) is not int or side <= 0 for side in size):
            return
        now = self._clock() if timestamp is None else timestamp
        if not isfinite(now) or self._last_timestamp is not None and now < self._last_timestamp:
            return
        if self._window is None:
            self._start(now)
        self._last_sequence, self._last_timestamp = frame_sequence, now
        self._window.observe(now, size)

    def tick(self):
        if self._window is None or self.result is not None:
            return
        now = self._clock()
        if self._phase == "idle":
            if now < self._window.end + _DISPATCH_GRACE_SECONDS:
                return
            self._workloads["idle"] = self._window.report(now, complete=True)
            self._phase = "speaking"
            self._start(now)
        window = self._window
        try:
            self._playback.update(min(now, window.end) - self._started, ending=now >= window.end)
        except Exception:
            self.finish("fixture_playback_failed")
            return
        if now < window.end + _DISPATCH_GRACE_SECONDS:
            return
        self._workloads["speaking"] = window.report(now, complete=True)
        self._window = None
        self.finish()

    def finish(self, reason=None):
        if self.result is not None:
            return self.result
        now = self._clock()
        if self._window is not None:
            self._workloads[self._phase] = self._window.report(now, complete=False)
        try:
            self._playback.stop()
        except Exception:
            reason = reason or "fixture_playback_failed"
        empty = _FrameWindow(now, self._measure_seconds)
        workloads = {name: self._workloads.get(name) or empty.report(now, complete=False)
                     for name in WORKLOADS}
        workloads["speaking"].update(fixture_segments_played=self._playback.played_segments,
                                     fixture_voiced_positions=self._playback.voiced_positions)
        if reason is None:
            if not all(phase["complete"] for phase in workloads.values()):
                reason = "incomplete_measurement"
            elif any(phase["presented_frames"] < 2 for phase in workloads.values()):
                reason = "insufficient_presentations"
        self.result = {"presenter": self.presenter, "renderer": self._renderer,
                       "workloads": workloads, "failure": reason}
        self._on_complete(self.result)
        return self.result


def _trial_metrics(run):
    if run["failure"] is not None or not run["renderer"] or not run["environment"]:
        raise ValueError("missing trial evidence")
    workloads = [run["workloads"][name] for name in WORKLOADS]
    sizes = set()
    for phase in workloads:
        if (phase["complete"] is not True or phase["observation_s"] != MEASURE_SECONDS
                or phase["presented_frames"] < 2 or len(phase["framebuffer_sizes"]) != 1):
            raise ValueError("incomplete trial evidence")
        if any(not isfinite(phase[key]) or phase[key] < 0 for key in (
                "fps", "interval_p95_ms", "interval_p99_ms", "gaps_over_25_ms")):
            raise ValueError("invalid trial metrics")
        sizes.add(tuple(phase["framebuffer_sizes"][0]))
    if len(sizes) != 1:
        raise ValueError("the framebuffer changed during the trial")
    return sizes.pop()


def compare_scene_trials(baseline_runs, quick_runs):
    """Apply the performance gate to three alternating Widgets/Quick pairs."""
    result = {"passed": False, "mode": None, "slower_workload": None, "workloads": {},
              "p95_improvement_percent": None, "failures": []}
    failures = result["failures"]
    if len(baseline_runs) != 3 or len(quick_runs) != 3:
        failures.append("three_pairs_required")
        return result
    try:
        for runs, presenter in ((baseline_runs, "widgets"), (quick_runs, "qt-quick")):
            if any(run["presenter"] != presenter for run in runs):
                raise ValueError("unexpected presenter")
            if len({_trial_metrics(run) for run in runs}) != 1:
                raise ValueError("the presenter framebuffer varied between runs")
        baseline = baseline_runs[0]
        if any(run[key] != baseline[key] for run in (*baseline_runs, *quick_runs)
               for key in ("environment", "renderer")):
            raise ValueError("the trial environment or renderer varied between runs")
    except (KeyError, TypeError, ValueError, OverflowError):
        failures.append("incomplete_or_unmatched_trials")
        return result

    for name in WORKLOADS:
        widgets = [run["workloads"][name] for run in baseline_runs]
        quick = [run["workloads"][name] for run in quick_runs]
        metrics = {
            "baseline_median_p95_ms": median(run["interval_p95_ms"] for run in widgets),
            "quick_median_p95_ms": median(run["interval_p95_ms"] for run in quick),
            "baseline_median_p99_ms": median(run["interval_p99_ms"] for run in widgets),
            "quick_median_p99_ms": median(run["interval_p99_ms"] for run in quick),
            "baseline_gaps_over_25_ms": sum(run["gaps_over_25_ms"] for run in widgets),
            "quick_gaps_over_25_ms": sum(run["gaps_over_25_ms"] for run in quick),
            "quick_min_fps": min(run["fps"] for run in quick),
        }
        result["workloads"][name] = metrics
        if metrics["quick_min_fps"] < 58:
            failures.append(f"{name}_fps_below_58")
        if metrics["quick_gaps_over_25_ms"] > metrics["baseline_gaps_over_25_ms"]:
            failures.append(f"{name}_slow_gaps_increased")

    aggregate = result["workloads"]
    slower = max(WORKLOADS, key=lambda name: aggregate[name]["baseline_median_p95_ms"])
    result["slower_workload"] = slower
    baseline_p95 = aggregate[slower]["baseline_median_p95_ms"]
    quick_p95 = aggregate[slower]["quick_median_p95_ms"]
    if baseline_p95:
        result["p95_improvement_percent"] = (baseline_p95 - quick_p95) / baseline_p95 * 100
    if baseline_p95 <= 18:
        result["mode"] = "stable"
        for name, metrics in aggregate.items():
            if (metrics["quick_median_p95_ms"] > 18
                    or metrics["quick_median_p99_ms"] > metrics["baseline_median_p99_ms"]):
                failures.append(f"{name}_unstable_timing")
    else:
        result["mode"] = "improvement"
        if quick_p95 > .85 * baseline_p95:
            failures.append(f"{slower}_p95_improvement_below_15_percent")
    result["passed"] = not failures
    return result
