import ctypes
import threading

import pytest

from amika.audio.dmo import (
    DMO_MEDIA_TYPE,
    DMO_OUTPUT_DATA_BUFFER,
    GUID,
    MediaBuffer,
    PROPERTIES,
    PROPVARIANT,
    WAVEFORMATEX,
    VoiceCaptureDmo,
    method,
)


def test_sdk_abi_sizes_for_windows_x64():
    assert ctypes.sizeof(GUID) == 16
    assert ctypes.sizeof(WAVEFORMATEX) == 18
    assert ctypes.sizeof(PROPVARIANT) == 24
    if ctypes.sizeof(ctypes.c_void_p) == 8:
        assert ctypes.sizeof(DMO_MEDIA_TYPE) == 88
        assert ctypes.sizeof(DMO_OUTPUT_DATA_BUFFER) == 32


def test_property_ids_include_sdk_feature_mode_gap():
    assert PROPERTIES["feature_mode"][0] == 5
    assert PROPERTIES["noise_suppression"][0] == 8
    assert PROPERTIES["automatic_gain"][0] == 9
    assert PROPERTIES["echo_suppression"][0] == 10


def test_media_buffer_rejects_provider_overrun_and_exposes_pcm_storage():
    buffer = MediaBuffer(16)
    set_length = method(buffer.pointer, 3, ctypes.c_int32, ctypes.c_uint32)
    assert set_length(buffer.pointer, 17) < 0
    assert buffer.length == 0
    assert set_length(buffer.pointer, 8) == 0
    data, length = ctypes.c_void_p(), ctypes.c_uint32()
    get_buffer = method(
        buffer.pointer,
        5,
        ctypes.c_int32,
        ctypes.POINTER(ctypes.c_void_p),
        ctypes.POINTER(ctypes.c_uint32),
    )
    assert get_buffer(buffer.pointer, ctypes.byref(data), ctypes.byref(length)) == 0
    assert length.value == 8
    assert data.value == ctypes.addressof(buffer.data)


def test_capture_seconds_validation_does_not_allocate_stream():
    dmo = object.__new__(VoiceCaptureDmo)
    with pytest.raises(ValueError):
        dmo.capture_pcm(31)
    with pytest.raises(ValueError):
        dmo.capture_pcm(0)


@pytest.fixture
def streaming_dmo(monkeypatch):
    from amika.audio import dmo as implementation

    owner = object.__new__(VoiceCaptureDmo)
    owner.thread_id = threading.get_ident()
    owner.sample_rate = 16000
    owner.streaming = False
    owner._capture_buffer = None
    owner.media = ctypes.c_void_p()
    chunks, calls = [], []
    errors = {}

    def native_method(pointer, index, *types):
        def operation(*args):
            calls.append(index)
            if index in errors:
                return errors[index]
            if index == 22:
                chunk = chunks.pop(0) if chunks else b''
                buffer = owner._capture_buffer
                ctypes.memmove(buffer.data, chunk, len(chunk))
                buffer.length = len(chunk)
                output = ctypes.cast(args[3], ctypes.POINTER(DMO_OUTPUT_DATA_BUFFER)).contents
                output.dwStatus = 0x01000000 if chunks else 0
            return 0
        return operation

    monkeypatch.setattr(implementation, 'method', native_method)
    return owner, chunks, calls, errors


def test_streaming_pcm_splits_native_buffers_into_bounded_ordered_frames(streaming_dmo):
    owner, chunks, calls, _ = streaming_dmo
    pcm = b'\x01\x00' * 2300
    chunks.extend((pcm[:3000], pcm[3000:]))
    iterator = owner.iter_pcm(1, cancelled=lambda: not chunks and calls.count(22) >= 2)
    frames = list(iterator)
    assert b''.join(frames) == pcm
    assert [len(frame) for frame in frames] == [1024] * 4 + [504]
    assert all(type(frame) is bytes and len(frame) <= 4096 and len(frame) % 2 == 0 for frame in frames)
    assert calls[0] == 18 and calls[-1] == 19 and calls.count(19) == 1
    assert not owner.streaming and owner._capture_buffer is None


def test_streaming_pcm_never_exceeds_selected_duration_sample_budget(streaming_dmo):
    owner, chunks, calls, _ = streaming_dmo
    chunks.append(b'\x02\x00' * 1000)
    frames = list(owner.iter_pcm(.01, frame_samples=128))
    assert b''.join(frames) == b'\x02\x00' * 160
    assert [len(frame) for frame in frames] == [256, 64]
    assert calls == [18, 22, 19]


def test_closing_streaming_generator_releases_native_resources_on_owner_thread(streaming_dmo):
    owner, chunks, calls, _ = streaming_dmo
    chunks.append(b'\x02\x00' * 1500)
    iterator = owner.iter_pcm(1)
    assert next(iterator) == b'\x02\x00' * 512
    assert owner.streaming and owner._capture_buffer is not None
    iterator.close()
    assert calls[-1] == 19 and not owner.streaming and owner._capture_buffer is None


def test_native_stream_failure_releases_capture_and_never_yields_pcm(streaming_dmo):
    owner, chunks, calls, errors = streaming_dmo
    errors[22] = ctypes.c_int32(0x80004005).value
    with pytest.raises(RuntimeError):
        list(owner.iter_pcm(1))
    assert calls == [18, 22, 19]
    assert not owner.streaming and owner._capture_buffer is None


def test_failed_stream_resource_release_retains_buffer_for_owned_close(streaming_dmo):
    owner, chunks, calls, errors = streaming_dmo
    errors[19] = ctypes.c_int32(0x80004005).value
    iterator = owner.iter_pcm(1, cancelled=lambda: True)
    with pytest.raises(RuntimeError):
        next(iterator)
    assert calls == [18, 19] and owner.streaming and owner._capture_buffer is not None


def test_partial_pcm16_native_frame_is_rejected_before_yield(streaming_dmo):
    owner, chunks, calls, _ = streaming_dmo
    chunks.append(b'x')
    with pytest.raises(RuntimeError):
        next(owner.iter_pcm(1))
    assert calls[-1] == 19 and not owner.streaming


def test_stream_generator_rejects_cross_thread_execution_before_allocation(streaming_dmo):
    owner, _, calls, _ = streaming_dmo
    iterator = owner.iter_pcm(1)
    errors = []

    def other_thread():
        try:
            next(iterator)
        except Exception as error:
            errors.append(error)

    thread = threading.Thread(target=other_thread)
    thread.start()
    thread.join(timeout=1)
    assert not thread.is_alive() and len(errors) == 1 and isinstance(errors[0], RuntimeError)
    assert calls == []


@pytest.mark.parametrize('seconds', [True, 0, -1, 31, None, '1', float('nan'), float('inf')])
def test_stream_capture_duration_validation_precedes_native_access(seconds):
    owner = object.__new__(VoiceCaptureDmo)
    with pytest.raises(ValueError):
        next(owner.iter_pcm(seconds))


@pytest.mark.parametrize('samples', [True, 0, -1, 2049, None, '512'])
def test_stream_frame_bound_validation_precedes_native_access(samples):
    owner = object.__new__(VoiceCaptureDmo)
    with pytest.raises(ValueError):
        next(owner.iter_pcm(1, frame_samples=samples))
