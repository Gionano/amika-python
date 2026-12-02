"""Qt ownership and playback acknowledgments for the native WASAPI prototype."""

import time
from dataclasses import asdict

from PySide6.QtCore import QCoreApplication, QObject, QTimer, Signal

from .clock import PlaybackClock, pause_frames
from .progressive_pcm import ProgressivePcmFeed
from .wasapi import ProgressiveRenderSnapshot, RenderSnapshot, validate_pcm
from .wasapi_worker import PlaybackOutcome, WasapiStreamWorker, WasapiWorker


class WasapiPcmPlayer(QObject):
    finished = Signal(object)  # PlaybackResult
    position_changed = Signal(object, float)  # identity, voice clock

    def __init__(self, parent=None, *, worker_factory=WasapiWorker,
                 stream_worker_factory=WasapiStreamWorker):
        super().__init__(parent)
        self.clock = PlaybackClock()
        self.worker_factory = worker_factory
        self.stream_worker_factory = stream_worker_factory
        self.worker = None
        self._feed = None
        self.retired = []
        self.last_evidence = None
        self.timer = QTimer(self)
        self.timer.setInterval(5)
        self.timer.timeout.connect(self._poll)
        app = QCoreApplication.instance()
        if app is not None:
            app.aboutToQuit.connect(self.cancel)

    def play(self, pcm: bytes, sample_rate: int, channels: int = 1, *,
             turn_id="probe", speech_id="probe", segment_id="probe",
             pause_before_ms=0, pause_after_ms=0):
        self._check_available()
        voice_frames = validate_pcm(pcm, sample_rate, channels)
        frame_bytes = channels * 2
        before = pause_frames(pause_before_ms, sample_rate)
        after = pause_frames(pause_after_ms, sample_rate)
        data = bytes(before * frame_bytes) + pcm + bytes(after * frame_bytes)
        validate_pcm(data, sample_rate, channels)
        token = self.clock.begin(turn_id, speech_id, segment_id,
                                 sample_rate=sample_rate, voice_frames=voice_frames,
                                 pause_before_ms=pause_before_ms, pause_after_ms=pause_after_ms)
        self.last_evidence = None
        try:
            self.worker = self.worker_factory(data, sample_rate, channels)
            self.clock.generation_ended(token)
            self.timer.start()
        except Exception:
            self.cancel("playback_worker_failed")
        return token

    def play_stream(self, feed, *, turn_id, speech_id, segment_id,
                    pause_before_ms=0, pause_after_ms=0):
        self._check_available()
        if type(feed) is not ProgressivePcmFeed:
            raise ValueError("A progressive PCM feed is required")
        voice, sealed, cancelled = feed.state()
        if cancelled or not voice:
            raise ValueError("The PCM feed lacks active voice frames")
        token = self.clock.begin(turn_id, speech_id, segment_id, sample_rate=feed.sample_rate,
            voice_frames=voice, pause_before_ms=pause_before_ms, pause_after_ms=pause_after_ms,
            progressive=True)
        self._feed = feed
        self.last_evidence = None
        try:
            self.worker = self.stream_worker_factory(feed, self.clock.before_frames, self.clock.after_frames)
            if sealed:
                self.clock.generation_ended(token)
            self.timer.start()
        except Exception:
            self.cancel("playback_worker_failed")
        return token

    def _check_available(self):
        if self.clock.identity is not None:
            raise RuntimeError("The playback device is already owned")
        self.retired = [old for old in self.retired if not old.stopped]
        if self.retired:
            raise RuntimeError("The previous playback process is still stopping")

    def _valid_snapshot(self, snapshot):
        if type(snapshot) is not RenderSnapshot or type(snapshot.drained) is not bool:
            return False
        for name in ('frames', 'total_frames', 'device_position', 'device_frequency', 'padding_frames'):
            if type(getattr(snapshot, name)) is not int or not 0 <= getattr(snapshot, name) < 2**64:
                return False
        if (snapshot.total_frames != self.clock.total_frames or not snapshot.device_frequency
                or not self.clock.processed_frames <= snapshot.frames <= snapshot.total_frames
                or not 0 <= snapshot.padding_frames <= snapshot.total_frames
                or snapshot.frames != min(snapshot.total_frames,
                    snapshot.device_position * self.clock.sample_rate // snapshot.device_frequency)
                or snapshot.drained != (snapshot.frames == snapshot.total_frames and snapshot.padding_frames == 0)):
            return False
        previous = self.last_evidence
        if previous is not None and 'device_frequency' in previous:
            if (snapshot.device_frequency != previous['device_frequency']
                    or snapshot.device_position < previous['device_position']
                    or snapshot.padding_frames > previous['padding_frames']):
                return False
        return True

    def _valid_progressive_snapshot(self, snapshot, sealed):
        if type(snapshot) is not ProgressiveRenderSnapshot or type(snapshot.drained) is not bool:
            return False
        for name in ('frames', 'total_frames', 'epoch_start', 'device_position', 'device_frequency', 'padding_frames'):
            if type(getattr(snapshot, name)) is not int or not 0 <= getattr(snapshot, name) < 2**64:
                return False
        available = self.clock.before_frames + self.clock.voice_frames + (self.clock.after_frames if sealed else 0)
        epoch_length = snapshot.total_frames - snapshot.epoch_start
        if (not 0 < snapshot.total_frames <= available or not snapshot.device_frequency or epoch_length <= 0
                or not 0 <= snapshot.padding_frames <= epoch_length
                or not snapshot.epoch_start <= snapshot.frames <= snapshot.total_frames
                or snapshot.frames < self.clock.processed_frames
                or snapshot.frames != snapshot.epoch_start + min(epoch_length - snapshot.padding_frames,
                    snapshot.device_position * self.clock.sample_rate // snapshot.device_frequency)
                or snapshot.drained and (not sealed or snapshot.frames != self.clock.total_frames
                    or snapshot.padding_frames != 0)):
            return False
        previous = self.last_evidence
        if previous is not None:
            if (snapshot.total_frames < previous['total_frames']
                    or snapshot.device_frequency != previous['device_frequency']):
                return False
            if snapshot.epoch_start == previous['epoch_start']:
                extra = snapshot.total_frames - previous['total_frames']
                return (snapshot.device_position >= previous['device_position']
                    and snapshot.padding_frames <= previous['padding_frames'] + extra)
            # An epoch may be skipped by the GUI's latest-snapshot polling.
            return snapshot.epoch_start >= previous['total_frames']
        return True

    def _poll(self):
        token, worker = self.clock.identity, self.worker
        self.retired = [old for old in self.retired if not old.stopped]
        if token is None or worker is None:
            return
        outcome = worker.result
        if outcome is not None and (type(outcome) is not PlaybackOutcome or type(outcome.played) is not bool
                or outcome.played and outcome.reason != 'played'):
            self.cancel('device_clock_failed')
            return
        # Capture the published device snapshot before taking the producer's
        # prefix. Otherwise a concurrent refill could outrun a stale limit.
        snapshot = outcome.snapshot if outcome is not None and outcome.played else worker.latest
        feed, sealed = self._feed, False
        if feed is not None:
            voice, sealed, cancelled = feed.state()
            if cancelled or outcome is not None and not outcome.played:
                if outcome is not None and outcome.hresult is not None:
                    self.last_evidence = {"hresult": outcome.hresult}
                self.cancel(outcome.reason if outcome is not None and not outcome.played else 'cancelled')
                return
            try:
                if voice != self.clock.voice_frames:
                    self.clock.grow(token, voice)
                if sealed and not cancelled:
                    self.clock.generation_ended(token)
            except ValueError:
                self.cancel('device_clock_failed')
                return
        # Native progress is useful for animation but never acknowledges speech:
        # successful process cleanup and final outcome are required too.
        if snapshot is not None:
            valid = (self._valid_snapshot(snapshot) if feed is None
                else self._valid_progressive_snapshot(snapshot, sealed and not cancelled))
            if not valid:
                self.cancel("device_clock_failed")
                return
            try:
                self.clock.advance(token, snapshot.frames,
                                   drained=bool(outcome and outcome.played and snapshot.drained))
            except ValueError:
                self.cancel("device_clock_failed")
                return
            self.last_evidence = asdict(snapshot)
            self.position_changed.emit(token, self.clock.voice_position_seconds)
            # A position subscriber may cancel or begin a replacement segment.
            if not self.clock.current(token) or self.worker is not worker:
                return
        if outcome is None:
            return
        if not outcome.played:
            if outcome.hresult is not None:
                self.last_evidence = {"hresult": outcome.hresult}
            self.cancel(outcome.reason)
            return
        if snapshot is None:
            self.cancel('device_drain_unverified')
            return
        if worker.stopped is not True:
            self.cancel('playback_cleanup_failed')
            return
        result = self.clock.acknowledge(token)
        if result is None:
            self.cancel("device_drain_unverified")
            return
        self.timer.stop()
        self.worker = None  # Successful result already includes child cleanup.
        self._feed = None
        self.finished.emit(result)

    def cancel(self, reason="cancelled", *, muted=False):
        result = self.clock.invalidate(reason, muted=muted)
        worker, self.worker = self.worker, None
        feed, self._feed = self._feed, None
        if feed is not None:
            feed.cancel()
        self.timer.stop()
        if worker is not None:
            worker.cancel()
            self.retired.append(worker)
        if result is not None:
            self.finished.emit(result)
        return result

    def close(self, timeout: float = 2.0) -> bool:
        """Call after the Qt event loop exits, never from an interactive GUI slot."""
        self.cancel()
        deadline = time.monotonic() + max(0.0, timeout)
        closed = True
        for worker in self.retired:
            closed = worker.close(max(0.0, deadline - time.monotonic())) and closed
        self.retired = [worker for worker in self.retired if not worker.stopped]
        return closed
