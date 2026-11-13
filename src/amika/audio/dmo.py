"""Voice Capture DMO COM adapter, using the Windows SDK contracts directly.

No microphone is opened by activation/type negotiation. ``capture_pcm`` is the
explicit device operation. Use a real active stream on the default speaker;
without that far-end stream Windows cannot produce AEC output in source mode.
"""

import ctypes as C
import math
import os
import threading
import time
import uuid
from dataclasses import dataclass

HRESULT = C.c_int32
DWORD = C.c_uint32
ULONG = C.c_uint32
CALL = getattr(C, "WINFUNCTYPE", C.CFUNCTYPE)


class GUID(C.Structure):
    _fields_ = [("data", C.c_ubyte * 16)]

    @classmethod
    def of(cls, value: str):
        return cls((C.c_ubyte * 16).from_buffer_copy(uuid.UUID(value).bytes_le))


class PROPERTYKEY(C.Structure):
    _fields_ = [("fmtid", GUID), ("pid", DWORD)]


class VariantData(C.Union):
    _fields_ = [("integer", C.c_int32), ("boolean", C.c_int16), ("reserved", C.c_ubyte * 16)]


class PROPVARIANT(C.Structure):
    _fields_ = [("vt", C.c_uint16), ("reserved", C.c_uint16 * 3), ("value", VariantData)]


class WAVEFORMATEX(C.Structure):
    _pack_ = 1
    _fields_ = [
        ("wFormatTag", C.c_uint16),
        ("nChannels", C.c_uint16),
        ("nSamplesPerSec", DWORD),
        ("nAvgBytesPerSec", DWORD),
        ("nBlockAlign", C.c_uint16),
        ("wBitsPerSample", C.c_uint16),
        ("cbSize", C.c_uint16),
    ]


class DMO_MEDIA_TYPE(C.Structure):
    _fields_ = [
        ("majortype", GUID),
        ("subtype", GUID),
        ("bFixedSizeSamples", C.c_int32),
        ("bTemporalCompression", C.c_int32),
        ("lSampleSize", ULONG),
        ("formattype", GUID),
        ("pUnk", C.c_void_p),
        ("cbFormat", ULONG),
        ("pbFormat", C.c_void_p),
    ]


class DMO_OUTPUT_DATA_BUFFER(C.Structure):
    _fields_ = [
        ("pBuffer", C.c_void_p),
        ("dwStatus", DWORD),
        ("rtTimestamp", C.c_int64),
        ("rtTimelength", C.c_int64),
    ]


CLSID_AEC = GUID.of("745057c7-f353-4f2d-a7ee-58434477730e")
IID_MEDIA_OBJECT = GUID.of("d8ad0f58-5494-4102-97c5-ec798e59bcf4")
IID_PROPERTY_STORE = GUID.of("886d8eeb-8cf2-4446-8d02-cdba1dbdcf99")
PROPERTY_SET = GUID.of("6f52c567-0360-4bd2-9617-ccbf1421c939")

# PID_FIRST_USABLE == 2, as specified in wmcodecdsp.h. FEATURE_MODE is PID 5.
PROPERTIES = {
    "system_mode": (2, 3, 0),  # VT_I4, SINGLE_CHANNEL_AEC
    "source_mode": (3, 11, True),  # VT_BOOL
    "device_indexes": (4, 3, -1),  # Default render/capture endpoints (two 0xffff WORDs)
    "feature_mode": (5, 11, True),
    "noise_suppression": (8, 3, 1),
    "automatic_gain": (9, 11, True),
    "echo_suppression": (10, 3, 1),
}


class DmoError(RuntimeError):
    def __init__(self, operation: str, code: int):
        self.operation = operation
        self.code = code & 0xFFFFFFFF
        super().__init__(f"{operation}: HRESULT 0x{self.code:08X}")


def check(code: int, operation: str) -> None:
    if code < 0:
        raise DmoError(operation, code)


def method(pointer, index: int, restype, *argtypes):
    vtable = C.cast(pointer, C.POINTER(C.POINTER(C.c_void_p))).contents
    return CALL(restype, C.c_void_p, *argtypes)(vtable[index])


def release(pointer) -> None:
    if pointer:
        method(pointer, 2, ULONG)(pointer)


@dataclass(frozen=True)
class DmoCapabilities:
    activated: bool
    configured: bool
    pcm_sample_rate: int
    capture_started: bool = False
    aec_physical_test_passed: bool = False


class VoiceCaptureDmo:
    """COM lifetime is bound to the constructing thread. No shared GUI objects."""

    def __init__(self, sample_rate: int = 16000):
        if os.name != "nt":
            raise OSError("Voice Capture DMO requires Windows")
        if sample_rate not in (8000, 16000, 22050):
            raise ValueError("Unsupported Voice Capture DMO sample rate")
        self.thread_id = threading.get_ident()
        self.sample_rate = sample_rate
        self.media = C.c_void_p()
        self.properties = C.c_void_p()
        self.streaming = False
        self._capture_buffer = None
        self.ole = C.OleDLL("ole32")
        self.ole.CoInitializeEx.argtypes = [C.c_void_p, DWORD]
        self.ole.CoInitializeEx.restype = HRESULT
        code = self.ole.CoInitializeEx(None, 2)  # COINIT_APARTMENTTHREADED
        self.initialized = code in (0, 1)
        if code not in (0, 1, C.c_int32(0x80010106).value):
            check(code, "CoInitializeEx")
        try:
            self.ole.CoCreateInstance.argtypes = [
                C.POINTER(GUID),
                C.c_void_p,
                DWORD,
                C.POINTER(GUID),
                C.POINTER(C.c_void_p),
            ]
            self.ole.CoCreateInstance.restype = HRESULT
            check(
                self.ole.CoCreateInstance(
                    C.byref(CLSID_AEC), None, 1, C.byref(IID_MEDIA_OBJECT), C.byref(self.media)
                ),
                "CoCreateInstance(CWMAudioAEC)",
            )
            check(
                method(self.media, 0, HRESULT, C.POINTER(GUID), C.POINTER(C.c_void_p))(
                    self.media, C.byref(IID_PROPERTY_STORE), C.byref(self.properties)
                ),
                "QueryInterface(IPropertyStore)",
            )
            self.configure()
        except BaseException:
            self.close()
            raise

    def configure(self) -> None:
        self._require_thread()
        for name, (pid, vt, value) in PROPERTIES.items():
            key = PROPERTYKEY(PROPERTY_SET, pid)
            variant = PROPVARIANT()
            variant.vt = vt
            if vt == 11:
                variant.value.boolean = -1 if value else 0
            else:
                variant.value.integer = value
            check(
                method(self.properties, 6, HRESULT, C.POINTER(PROPERTYKEY), C.POINTER(PROPVARIANT))(
                    self.properties, C.byref(key), C.byref(variant)
                ),
                f"SetValue({name})",
            )
            observed = PROPVARIANT()
            check(
                method(self.properties, 5, HRESULT, C.POINTER(PROPERTYKEY), C.POINTER(PROPVARIANT))(
                    self.properties, C.byref(key), C.byref(observed)
                ),
                f"GetValue({name})",
            )
            actual = bool(observed.value.boolean) if observed.vt == 11 else observed.value.integer
            matches = observed.vt == vt and actual == value
            self.ole.PropVariantClear(C.byref(observed))
            if not matches:
                raise DmoError(f"VerifyValue({name})", C.c_int32(0x80004005).value)
        wave = WAVEFORMATEX(1, 1, self.sample_rate, self.sample_rate * 2, 2, 16, 0)
        media_type = DMO_MEDIA_TYPE(
            GUID.of("73647561-0000-0010-8000-00aa00389b71"),
            GUID.of("00000001-0000-0010-8000-00aa00389b71"),
            1,
            0,
            2,
            GUID.of("05589f81-c356-11ce-bf01-00aa0055595a"),
            None,
            C.sizeof(wave),
            C.cast(C.pointer(wave), C.c_void_p),
        )
        check(
            method(self.media, 9, HRESULT, DWORD, C.POINTER(DMO_MEDIA_TYPE), DWORD)(
                self.media, 0, C.byref(media_type), 0
            ),
            "SetOutputType(PCM16 mono)",
        )

    def capture_pcm(self, seconds: float, *, cancelled=lambda: False) -> bytes:
        """Capture after explicit opt-in. An active matching render stream is required."""
        if not 0 < seconds <= 30:
            raise ValueError("Probe capture must be between 0 and 30 seconds")
        self._require_thread()
        check(method(self.media, 18, HRESULT)(self.media), "AllocateStreamingResources")
        self.streaming = True
        buffer = self._capture_buffer = MediaBuffer(self.sample_rate * 2)
        output = DMO_OUTPUT_DATA_BUFFER(buffer.pointer, 0, 0, 0)
        flags = DWORD()
        captured = bytearray()
        byte_limit = round(seconds * self.sample_rate) * 2
        deadline = time.monotonic() + seconds
        try:
            while time.monotonic() < deadline and not cancelled():
                buffer.length = 0
                output.dwStatus = 0
                code = method(
                    self.media,
                    22,
                    HRESULT,
                    DWORD,
                    DWORD,
                    C.POINTER(DMO_OUTPUT_DATA_BUFFER),
                    C.POINTER(DWORD),
                )(self.media, 0, 1, C.byref(output), C.byref(flags))
                check(code, "ProcessOutput")
                if buffer.length:
                    remaining = byte_limit - len(captured)
                    captured.extend(buffer.data.raw[: min(remaining, buffer.length)])
                    if len(captured) >= byte_limit:
                        break
                if not output.dwStatus & 0x01000000:  # DMO_OUTPUT_DATA_BUFFERF_INCOMPLETE
                    time.sleep(0.005)
        finally:
            check(method(self.media, 19, HRESULT)(self.media), "FreeStreamingResources")
            self.streaming = False
            self._capture_buffer = None
        return bytes(captured)

    def iter_pcm(self, seconds: float, *, cancelled=lambda: False, frame_samples=512):
        """Yield bounded PCM16 chunks on the owning thread; close releases capture.

        Source-mode AEC still requires an active matching speaker stream. The
        configured preset does not establish measured physical echo rejection.
        """
        if (type(seconds) not in (int, float) or not math.isfinite(seconds)
                or not 0 < seconds <= 30):
            raise ValueError("Streaming capture requires 0..30 seconds")
        if type(frame_samples) is not int or not 1 <= frame_samples <= 2048 or not callable(cancelled):
            raise ValueError("Streaming capture requires bounded frames and cancellation")
        self._require_thread()
        if self.streaming:
            raise RuntimeError("Capture resources are already owned")
        check(method(self.media, 18, HRESULT)(self.media), "AllocateStreamingResources")
        self.streaming = True
        buffer = self._capture_buffer = MediaBuffer(self.sample_rate * 2)
        output = DMO_OUTPUT_DATA_BUFFER(buffer.pointer, 0, 0, 0)
        flags = DWORD()
        pending = bytearray()
        captured = 0
        byte_limit = round(seconds * self.sample_rate) * 2
        frame_bytes = frame_samples * 2
        deadline = time.monotonic() + seconds
        try:
            while time.monotonic() < deadline and not cancelled() and captured < byte_limit:
                buffer.length = 0
                output.dwStatus = 0
                code = method(self.media, 22, HRESULT, DWORD, DWORD,
                              C.POINTER(DMO_OUTPUT_DATA_BUFFER), C.POINTER(DWORD))(
                                  self.media, 0, 1, C.byref(output), C.byref(flags))
                check(code, "ProcessOutput")
                if buffer.length % 2:
                    raise RuntimeError("Native capture returned incomplete PCM16")
                if buffer.length:
                    data = buffer.data.raw[:min(byte_limit - captured, buffer.length)]
                    captured += len(data)
                    pending.extend(data)
                    while len(pending) >= frame_bytes:
                        frame = bytes(pending[:frame_bytes])
                        del pending[:frame_bytes]
                        yield frame
                if not output.dwStatus & 0x01000000:
                    time.sleep(.005)
            if pending:
                yield bytes(pending)
        finally:
            check(method(self.media, 19, HRESULT)(self.media), "FreeStreamingResources")
            self.streaming = False
            self._capture_buffer = None

    def close(self) -> None:
        self._require_thread()
        if self.streaming:
            method(self.media, 19, HRESULT)(self.media)
            self.streaming = False
        release(self.properties)
        release(self.media)
        self._capture_buffer = None  # keep COM callbacks alive through native release
        self.properties = C.c_void_p()
        self.media = C.c_void_p()
        if self.initialized:
            self.ole.CoUninitialize()
            self.initialized = False

    def _require_thread(self) -> None:
        if threading.get_ident() != self.thread_id:
            raise RuntimeError(
                "Voice Capture DMO must be used and released on its owning COM thread"
            )

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()


class MediaBuffer:
    """Minimal IMediaBuffer COM object; callbacks remain alive for ProcessOutput."""

    def __init__(self, capacity: int):
        self.capacity = capacity
        self.length = 0
        self.references = 1
        self.data = C.create_string_buffer(capacity)
        unknown = uuid.UUID("00000000-0000-0000-c000-000000000046").bytes_le
        media_buffer = uuid.UUID("59eff8b9-938c-4a26-82f2-95cb84cdc837").bytes_le

        def query(_, iid, result):
            if bytes(iid.contents.data) not in (unknown, media_buffer):
                result[0] = None
                return C.c_int32(0x80004002).value
            result[0] = self.pointer
            self.references += 1
            return 0

        def add_ref(_):
            self.references += 1
            return self.references

        def drop_ref(_):
            self.references -= 1
            return self.references

        def set_length(_, length):
            if length > self.capacity:
                return C.c_int32(0x80070057).value
            self.length = length
            return 0

        def max_length(_, result):
            result[0] = self.capacity
            return 0

        def get_buffer(_, data, length):
            if data:
                data[0] = C.cast(self.data, C.c_void_p)
            if length:
                length[0] = self.length
            return 0

        self.callbacks = [
            CALL(HRESULT, C.c_void_p, C.POINTER(GUID), C.POINTER(C.c_void_p))(query),
            CALL(ULONG, C.c_void_p)(add_ref),
            CALL(ULONG, C.c_void_p)(drop_ref),
            CALL(HRESULT, C.c_void_p, DWORD)(set_length),
            CALL(HRESULT, C.c_void_p, C.POINTER(DWORD))(max_length),
            CALL(HRESULT, C.c_void_p, C.POINTER(C.c_void_p), C.POINTER(DWORD))(get_buffer),
        ]
        self.vtable = (C.c_void_p * 6)(
            *(C.cast(callback, C.c_void_p).value for callback in self.callbacks)
        )
        self.object = (C.c_void_p * 1)(C.cast(self.vtable, C.c_void_p).value)
        self.pointer = C.cast(self.object, C.c_void_p)


def probe_dmo() -> dict:
    """Activation/configuration only; this never allocates capture resources."""
    result = {"available": False, "capture_started": False, "physical_aec_passed": False}
    try:
        with VoiceCaptureDmo() as dmo:
            result.update(
                available=True,
                sample_rate=dmo.sample_rate,
                configured=True,
                mode="single_channel_aec",
                endpoints="default",
            )
    except (DmoError, OSError, ValueError) as error:
        result.update(error=str(error))
    return result
