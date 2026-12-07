"""A bounded PCM16 prefix shared with one disposable WASAPI process."""

import multiprocessing as mp
import sys
from array import array
from math import sqrt


_SEALED = 1


class ProgressivePcmFeed:
    """One voice segment. Appended frames never change after publication."""

    def __init__(self, sample_rate=44100, channels=1):
        if (type(sample_rate) is not int or not 8000 <= sample_rate <= 192000
                or type(channels) is not int or channels not in (1, 2)):
            raise ValueError("PCM16 mono/stereo at 8..192 kHz is required")
        self.sample_rate = sample_rate
        self.channels = channels
        self.frame_bytes = channels * 2
        self.max_voice_frames = sample_rate * 292 // 10
        context = mp.get_context("spawn")
        self._storage = context.RawArray("B", self.max_voice_frames * self.frame_bytes)
        self._prefix = context.Value("I", 0)
        self._cancelled = context.RawValue("I", 0)

    def state(self):
        # The aligned 32-bit marker publishes both bounds atomically on x64.
        # The device child reads without locking, so a killed child cannot
        # strand the producer or the GUI behind a shared lock.
        written, sealed = divmod(self._prefix.get_obj().value, 2)
        return written, bool(sealed), bool(self._cancelled.value)

    @property
    def voice_frames(self):
        return self.state()[0]

    @property
    def sealed(self):
        return self.state()[1]

    @property
    def cancelled(self):
        return self.state()[2]

    def append(self, pcm):
        if type(pcm) is not bytes or not pcm or len(pcm) % self.frame_bytes:
            raise ValueError("Complete PCM16 frames are required")
        with self._prefix.get_lock():
            written, sealed, cancelled = self.state()
            if sealed or cancelled:
                raise ValueError("The PCM feed is closed")
            end = written + len(pcm) // self.frame_bytes
            if end > self.max_voice_frames:
                raise ValueError("Progressive voice is limited to 29.2 seconds")
            with memoryview(self._storage).cast("B") as buf:
                buf[written * self.frame_bytes:end * self.frame_bytes] = pcm
            self._prefix.value = end * 2

    def seal(self):
        with self._prefix.get_lock():
            written, _, cancelled = self.state()
            if not written or cancelled:
                raise ValueError("A finished PCM feed requires audio")
            self._prefix.value = written * 2 | _SEALED

    def cancel(self):
        self._cancelled.value = 1

    def _read_frames(self, start, end):
        # The published prefix is immutable, so copying does not lock the producer.
        storage = self._storage
        if type(storage) is bytes:
            return storage[start * self.frame_bytes:end * self.frame_bytes]
        with memoryview(storage).cast("B") as buf:
            return bytes(buf[start * self.frame_bytes:end * self.frame_bytes])

    def complete_pcm(self):
        written, sealed, cancelled = self.state()
        if not sealed or cancelled:
            raise ValueError("A successfully sealed PCM feed is required")
        pcm = self._read_frames(0, written)
        if len(pcm) != written * self.frame_bytes or self.cancelled:
            raise ValueError("A successfully sealed PCM feed is required")
        return pcm

    def compact(self):
        """Release shared capacity on the controller after the child has exited."""
        with self._prefix.get_lock():
            written, sealed, cancelled = self.state()
            if cancelled:
                self._storage = b""
            elif sealed and type(self._storage) is not bytes:
                self._storage = self._read_frames(0, written)

    def playback_level(self, voice_frame):
        """Measure the trailing 20 ms of the confirmed voice position."""
        written, _, cancelled = self.state()
        if type(voice_frame) is not int or not 0 <= voice_frame <= written:
            raise ValueError("A published voice frame index is required")
        if not voice_frame or cancelled:
            return 0.0
        start = max(0, voice_frame - self.sample_rate // 50)
        samples = array("h", self._read_frames(start, voice_frame))
        if not samples:  # Cancellation and compaction can win after state().
            return 0.0
        if sys.byteorder != "little":
            samples.byteswap()
        rms = sqrt(sum(value * value for value in samples) / len(samples)) / 32768
        return min(1.0, rms * 4)
