"""Bounded PCM playback using one Windows WASAPI stream and its device clock.

The complete segment, including pause PCM, is submitted before Start. This
feasibility sink deliberately has no refill path: an underrun followed by a
refill would make a running device clock insufficient to count played samples.
IAudioClock.GetPosition/GetFrequency provide the speaker position for this
same stream; zero endpoint padding alone never establishes completion.

Contracts: learn.microsoft.com/windows/win32/api/audioclient/ (IAudioClient,
IAudioRenderClient and IAudioClock). Windows supplies every native dependency.
"""

import ctypes as C
import os
import threading
import time
from dataclasses import dataclass

from .dmo import DWORD, GUID, HRESULT, WAVEFORMATEX, method, release


CLSID_ENUMERATOR = GUID.of("bcde0395-e52f-467c-8e3d-c4579291692e")
IID_ENUMERATOR = GUID.of("a95664d2-9614-4f35-a746-de8db63617e6")
IID_CLIENT = GUID.of("1cb9ad4c-dbfa-4c32-b178-c2f568a703b2")
IID_RENDER = GUID.of("f294acfc-3146-4483-a7bf-addca7c260e2")
IID_CLOCK = GUID.of("cd63314f-3fba-4a1b-812c-ef96358728e7")
MAX_SECONDS = 30


class WasapiError(RuntimeError):
    """Value-free public failure, with an optional native HRESULT for diagnostics."""

    def __init__(self, code: str, hresult: int | None = None):
        self.code = code
        self.hresult = None if hresult is None else hresult & 0xFFFFFFFF
        super().__init__(code)


def validate_pcm(pcm: bytes, sample_rate: int, channels: int) -> int:
    if (
        type(pcm) is not bytes
        or type(sample_rate) is not int
        or not 8000 <= sample_rate <= 192000
        or type(channels) is not int
        or channels not in (1, 2)
        or not pcm
        or len(pcm) % (channels * 2)
    ):
        raise ValueError("Complete PCM16 mono/stereo frames at 8..192 kHz are required")
    frames = len(pcm) // (channels * 2)
    if frames > sample_rate * MAX_SECONDS:
        raise ValueError("A prebuffered segment, including pauses, must be at most 30 seconds")
    return frames


@dataclass(frozen=True)
class RenderSnapshot:
    frames: int
    total_frames: int
    device_position: int
    device_frequency: int
    padding_frames: int
    drained: bool


class DrainTracker:
    """Validate observations for a fresh, completely prebuffered stream only."""

    def __init__(self, total_frames: int, sample_rate: int, frequency: int):
        if any(type(value) is not int or value <= 0
               for value in (total_frames, sample_rate, frequency)):
            raise WasapiError("device_clock_failed")
        self.total_frames = total_frames
        self.sample_rate = sample_rate
        self.frequency = frequency
        self.previous_position = 0
        self.previous_padding = total_frames

    def observe(self, position: int, padding: int, *, accurate: bool = True) -> RenderSnapshot:
        if (
            not accurate
            or type(position) is not int
            or position < self.previous_position
            or type(padding) is not int
            or not 0 <= padding <= self.previous_padding
        ):
            raise WasapiError("device_clock_failed")
        self.previous_position, self.previous_padding = position, padding
        frames = min(self.total_frames, position * self.sample_rate // self.frequency)
        return RenderSnapshot(frames, self.total_frames, position, self.frequency,
                              padding, frames == self.total_frames and padding == 0)


class WasapiStream:
    """COM resources stay on the constructing worker thread; never use in Qt's GUI."""

    def __init__(self, pcm: bytes, sample_rate: int, channels: int):
        self.total_frames = validate_pcm(pcm, sample_rate, channels)
        if os.name != "nt":
            raise WasapiError("windows_required")
        self.sample_rate = sample_rate
        self.thread_id = threading.get_ident()
        self.initialized = False
        self.started = False
        self.closed = False
        self.enumerator = C.c_void_p()
        self.endpoint = C.c_void_p()
        self.client = C.c_void_p()
        self.render = C.c_void_p()
        self.clock = C.c_void_p()
        self.ole = C.WinDLL("ole32")
        self.ole.CoInitializeEx.argtypes = [C.c_void_p, DWORD]
        self.ole.CoInitializeEx.restype = HRESULT
        self.ole.CoUninitialize.argtypes = []
        self.ole.CoUninitialize.restype = None
        self.ole.CoCreateInstance.argtypes = [C.POINTER(GUID), C.c_void_p, DWORD,
                                             C.POINTER(GUID), C.POINTER(C.c_void_p)]
        self.ole.CoCreateInstance.restype = HRESULT
        code = self.ole.CoInitializeEx(None, 0)  # COINIT_MULTITHREADED in owned process.
        if code not in (0, 1):
            raise WasapiError("com_initialization_failed", code)
        self.initialized = True
        try:
            self._check(self.ole.CoCreateInstance(C.byref(CLSID_ENUMERATOR), None, 1,
                                                 C.byref(IID_ENUMERATOR),
                                                 C.byref(self.enumerator)))
            # eRender, eConsole: no capture endpoint is ever requested.
            self._call(self.enumerator, 4, [C.c_int, C.c_int, C.POINTER(C.c_void_p)],
                       0, 0, C.byref(self.endpoint))
            self._call(self.endpoint, 3, [C.POINTER(GUID), DWORD, C.c_void_p,
                                         C.POINTER(C.c_void_p)],
                       C.byref(IID_CLIENT), 23, None, C.byref(self.client))
            frame_bytes = channels * 2
            wave_format = WAVEFORMATEX(1, channels, sample_rate, sample_rate * frame_bytes,
                                       frame_bytes, 16, 0)
            duration = (self.total_frames * 10_000_000 + sample_rate - 1) // sample_rate
            # Shared mode, AUTOCONVERTPCM | SRC_DEFAULT_QUALITY. The Windows
            # audio engine converts this PCM format to the selected device mix.
            self._call(self.client, 3, [C.c_int, DWORD, C.c_int64, C.c_int64,
                                       C.POINTER(WAVEFORMATEX), C.POINTER(GUID)],
                       0, 0x88000000, duration, 0, C.byref(wave_format), None)
            capacity = DWORD()
            self._call(self.client, 4, [C.POINTER(DWORD)], C.byref(capacity))
            self.buffer_frames = capacity.value
            if self.buffer_frames < self.total_frames:
                raise WasapiError("prebuffer_capacity_insufficient")
            for iid, destination in ((IID_RENDER, self.render), (IID_CLOCK, self.clock)):
                self._call(self.client, 14, [C.POINTER(GUID), C.POINTER(C.c_void_p)],
                           C.byref(iid), C.byref(destination))
            frequency = C.c_uint64()
            self._call(self.clock, 3, [C.POINTER(C.c_uint64)], C.byref(frequency))
            self.tracker = DrainTracker(self.total_frames, sample_rate, frequency.value)
            # A fresh stream must start at zero; offsets from another stream
            # or a reused running stream cannot be applied to this segment.
            position, accurate = self._position()
            if position != 0 or not accurate:
                raise WasapiError("device_clock_not_reset")
            destination = C.c_void_p()
            self._call(self.render, 3, [DWORD, C.POINTER(C.c_void_p)],
                       self.total_frames, C.byref(destination))
            if not destination.value:
                raise WasapiError("render_buffer_invalid")
            C.memmove(destination, pcm, len(pcm))
            self._call(self.render, 4, [DWORD, DWORD], self.total_frames, 0)
        except BaseException:
            self.close()
            raise

    def _assert_owner(self):
        if threading.get_ident() != self.thread_id:
            raise WasapiError("wrong_com_thread")
        if self.closed:
            raise WasapiError("stream_closed")

    @staticmethod
    def _check(code):
        if code < 0:
            raise WasapiError("device_failed", code)
        return code

    def _call(self, pointer, index, argtypes, *args):
        self._assert_owner()
        return self._check(method(pointer, index, HRESULT, *argtypes)(pointer, *args))

    def _position(self):
        position = C.c_uint64()
        code = self._call(self.clock, 4, [C.POINTER(C.c_uint64), C.POINTER(C.c_uint64)],
                          C.byref(position), None)
        return position.value, code == 0  # S_FALSE is an inaccurate clock sample.

    def start(self):
        self._call(self.client, 10, [])
        self.started = True

    def snapshot(self) -> RenderSnapshot:
        if not self.started:
            raise WasapiError("stream_not_started")
        padding = DWORD()
        self._call(self.client, 6, [C.POINTER(DWORD)], C.byref(padding))
        position, accurate = self._position()
        return self.tracker.observe(position, padding.value, accurate=accurate)

    def close(self):
        if self.closed:
            return
        self._assert_owner()
        failure = None
        try:
            if self.started:
                self._call(self.client, 11, [])
                self.started = False
        except WasapiError as error:
            failure = error
        finally:
            for pointer in (self.clock, self.render, self.client, self.endpoint, self.enumerator):
                release(pointer)
                pointer.value = None
            if self.initialized:
                self.ole.CoUninitialize()
                self.initialized = False
            self.closed = True
        if failure:
            raise failure

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()


def render_segment(pcm, sample_rate, channels, cancel_event, publish,
                   *, stream_factory=WasapiStream, now=time.monotonic, wait=None):
    """Worker-only operation. Deadlines can fail playback but never complete it."""
    total_frames = validate_pcm(pcm, sample_rate, channels)
    deadline = now() + total_frames / sample_rate + 5
    wait = wait or cancel_event.wait
    if cancel_event.is_set():
        raise WasapiError("cancelled")
    with stream_factory(pcm, sample_rate, channels) as stream:
        if cancel_event.is_set():
            raise WasapiError("cancelled")
        stream.start()
        while True:
            if cancel_event.is_set():
                raise WasapiError("cancelled")
            if now() >= deadline:
                raise WasapiError("playback_timeout")
            snapshot = stream.snapshot()
            publish(snapshot)
            if snapshot.drained:
                break
            wait(0.005)
    # Cleanup is part of success. Cancellation that won while Stop was in
    # progress must not publish successful playback to the controller.
    if cancel_event.is_set():
        raise WasapiError("cancelled")
    return snapshot
