"""Qt PCM prototype; successful speech needs a verified native device clock."""

import wave
from pathlib import Path

from PySide6.QtCore import QByteArray, QBuffer, QIODevice, QObject, QTimer, Signal
from PySide6.QtMultimedia import QAudioFormat, QAudioSink, QMediaDevices, QtAudio

from .clock import PlaybackClock


def read_pcm_wav(path: Path) -> tuple[bytes, int, int]:
    """Phase-1 fixture input. Compressed speech decoding is a later PyAV port."""
    with wave.open(str(path), "rb") as source:
        if source.getsampwidth() != 2 or source.getcomptype() != "NONE":
            raise ValueError("The audio probe accepts uncompressed PCM16 WAV fixtures")
        channels, rate = source.getnchannels(), source.getframerate()
        if channels not in (1, 2) or not 8000 <= rate <= 192000:
            raise ValueError("Unsupported WAV channel count or sample rate")
        if source.getnframes() / rate > 120:
            raise ValueError("Probe fixtures must be at most 120 seconds")
        pcm = source.readframes(source.getnframes())
    if not pcm:
        raise ValueError("Audio fixture is empty")
    return pcm, rate, channels


class PcmPlayer(QObject):
    finished = Signal(object)  # PlaybackResult
    position_changed = Signal(object, float)  # identity, voice clock

    def __init__(self, parent=None, *, device_clock=None):
        super().__init__(parent)
        self.clock = PlaybackClock()
        # Qt processedUSecs/Idle only prove consumption from its ring buffer.
        # A vetted callback must supply actual rendered frames and host drain.
        self.device_clock = device_clock
        self.qt_frames_consumed = 0
        self.qt_buffer_consumed = False
        self.sink = None
        self.buffer = None
        self.timer = QTimer(self)
        self.timer.setInterval(5)
        self.timer.timeout.connect(self._poll)

    def play(
        self,
        pcm: bytes,
        sample_rate: int,
        channels: int = 1,
        *,
        turn_id: str = "probe",
        speech_id: str = "probe",
        segment_id: str = "probe",
        pause_before_ms: float = 0,
        pause_after_ms: float = 0,
    ):
        if self.clock.identity is not None:
            raise RuntimeError("The playback device is already owned")
        frame_bytes = channels * 2
        if channels not in (1, 2) or not pcm or len(pcm) % frame_bytes:
            raise ValueError("Complete PCM16 mono/stereo frames are required")
        device = QMediaDevices.defaultAudioOutput()
        if device.isNull():
            raise RuntimeError("No output audio device is available")
        audio_format = QAudioFormat()
        audio_format.setSampleRate(sample_rate)
        audio_format.setChannelCount(channels)
        audio_format.setSampleFormat(QAudioFormat.SampleFormat.Int16)
        if not device.isFormatSupported(audio_format):
            raise RuntimeError("The output device does not support this PCM fixture format")
        token = self.clock.begin(
            turn_id,
            speech_id,
            segment_id,
            sample_rate=sample_rate,
            voice_frames=len(pcm) // frame_bytes,
            pause_before_ms=pause_before_ms,
            pause_after_ms=pause_after_ms,
        )
        self.qt_frames_consumed = 0
        self.qt_buffer_consumed = False
        data = (
            bytes(self.clock.before_frames * frame_bytes)
            + pcm
            + bytes(self.clock.after_frames * frame_bytes)
        )
        self.buffer = QBuffer(self)
        self.buffer.setData(QByteArray(data))
        self.buffer.open(QIODevice.OpenModeFlag.ReadOnly)
        self.sink = QAudioSink(device, audio_format, self)
        self.sink.setVolume(0.5)
        self.clock.generation_ended(token)
        self.sink.start(self.buffer)
        if self.sink.error() not in (QtAudio.Error.NoError, QtAudio.Error.UnderrunError):
            self.cancel("device_failed")
            return token
        self.timer.start()
        return token

    def _poll(self):
        token = self.clock.identity
        if token is None or self.sink is None:
            return
        if self.sink.error() not in (QtAudio.Error.NoError, QtAudio.Error.UnderrunError):
            self.cancel("device_failed")
            return
        qt_frames = round(self.sink.processedUSecs() * self.clock.sample_rate / 1_000_000)
        self.qt_frames_consumed = min(self.clock.total_frames, qt_frames)
        qt_idle = self.sink.state() == QtAudio.State.IdleState and self.buffer.atEnd()
        self.qt_buffer_consumed = qt_idle and qt_frames >= self.clock.total_frames
        if self.device_clock is None:
            if self.qt_buffer_consumed:
                self.cancel("device_drain_unverified")
            return
        try:
            frames, drained = self.device_clock()
        except Exception:
            self.cancel("device_clock_failed")
            return
        # Sink clocks can freeze while suspended; wall time must never advance them.
        try:
            self.clock.advance(token, frames, drained=drained)
        except ValueError:
            self.cancel("device_clock_failed")
            return
        self.position_changed.emit(token, self.clock.voice_position_seconds)
        result = self.clock.acknowledge(token)
        if result is not None:
            self._release()
            self.finished.emit(result)

    def cancel(self, reason: str = "cancelled", *, muted: bool = False):
        result = self.clock.invalidate(reason, muted=muted)
        self._release()
        if result is not None:
            self.finished.emit(result)
        return result

    def _release(self):
        self.timer.stop()
        if self.sink is not None:
            sink, self.sink = self.sink, None
            sink.reset()  # cancellation must discard queued audio immediately
            sink.deleteLater()
        if self.buffer is not None:
            buffer, self.buffer = self.buffer, None
            buffer.close()
            buffer.deleteLater()


def probe_qt_audio() -> dict:
    """Only enumerate; no microphone stream is opened."""
    inputs, outputs = QMediaDevices.audioInputs(), QMediaDevices.audioOutputs()
    output = QMediaDevices.defaultAudioOutput()
    audio_format = QAudioFormat()
    audio_format.setSampleRate(16000)
    audio_format.setChannelCount(1)
    audio_format.setSampleFormat(QAudioFormat.SampleFormat.Int16)
    return {
        "input_count": len(inputs),
        "output_count": len(outputs),
        "default_input_available": not QMediaDevices.defaultAudioInput().isNull(),
        "default_output_available": not output.isNull(),
        "default_output_pcm16_16khz": not output.isNull()
        and output.isFormatSupported(audio_format),
        "capture_started": False,
        "playback_started": False,
    }
