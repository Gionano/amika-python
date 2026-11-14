"""Actual in-memory codecs and bounded cancellation; no providers or devices."""

from array import array
from io import BytesIO
import math
from threading import Event
import wave

import av
import pytest

from amika.audio import decode as decoder
from amika.audio.decode import (
    AudioDecodeError, MAX_ENCODED_BYTES, MAX_VOICE_FRAMES, SAMPLE_RATE, decode_audio,
)


def wav(pcm, rate=SAMPLE_RATE, channels=1):
    output = BytesIO()
    with wave.open(output, 'wb') as sink:
        sink.setnchannels(channels)
        sink.setsampwidth(2)
        sink.setframerate(rate)
        sink.writeframes(pcm)
    return output.getvalue()


def encoded(codec, container_format, *, streams=1):
    """Encode the same synthetic 100 ms tone using the installed native codecs."""
    output = BytesIO()
    samples = array('h', (
        round(9000 * math.sin(2 * math.pi * 440 * index / 48000))
        for index in range(4800)
    ))
    with av.open(output, mode='w', format=container_format) as sink:
        tracks = [sink.add_stream(codec, rate=48000) for _ in range(streams)]
        for track in tracks:
            track.layout = 'mono'
        # The first mux opens every encoder. Configure all tracks before that
        # point; changing another track's layout afterward violates its opened
        # native encoder shape and can crash rather than raise a Python error.
        for track in tracks:
            frame = av.AudioFrame(format='s16', layout='mono', samples=len(samples))
            frame.sample_rate = 48000
            frame.planes[0].update(samples.tobytes())
            for packet in track.encode(frame):
                sink.mux(packet)
        for track in tracks:
            for packet in track.encode(None):
                sink.mux(packet)
    return output.getvalue()


@pytest.fixture(scope='module')
def codec_data():
    return {
        'wav': encoded('pcm_s16le', 'wav'),
        'mp3': encoded('libmp3lame', 'mp3'),
        'opus': encoded('libopus', 'ogg'),
        'vorbis': encoded('libvorbis', 'ogg'),
    }


@pytest.mark.parametrize('audio_format', ['wav', 'mp3', 'opus'])
def test_actual_codecs_normalize_to_voice_pcm_and_prepare_rhythm(codec_data, audio_format):
    audio = decode_audio(codec_data[audio_format], audio_format)
    assert audio.sample_rate == SAMPLE_RATE and audio.channels == 1
    # Lossy container padding can add less than one 20 ms analysis bin.
    assert SAMPLE_RATE // 10 <= len(audio.pcm) // 2 < SAMPLE_RATE * 12 // 100
    samples = array('h')
    samples.frombytes(audio.pcm)
    assert any(samples) and max(abs(value) for value in samples) <= 32767
    crossings = sum(first <= 0 < second for first, second in zip(samples, samples[1:]))
    assert 39 <= crossings <= 48  # The 440 Hz tone survives decoding/resampling.
    rhythm = audio.rhythm
    assert rhythm['step'] == .02
    assert len(rhythm['envelope']) == math.ceil(len(samples) / (SAMPLE_RATE * .02))
    assert all(0 <= value <= 1 for value in rhythm['envelope'])
    assert any(item['kind'] == 'onset' for item in rhythm['events'])
    with pytest.raises(TypeError):
        rhythm['envelope'][0] = 0
    with pytest.raises(TypeError):
        rhythm['events'][0]['time'] = 2
    assert 'pcm=' not in repr(audio) and 'rhythm=' not in repr(audio)


def test_pcm_wav_has_exact_little_endian_samples_and_does_not_add_device_pauses():
    samples = array('h', [0, 1, -1, 32767, -32768, 1234, -4321] * 80)
    audio = decode_audio(wav(samples.tobytes()), 'wav')
    assert audio.pcm == samples.tobytes()


def test_stereo_resampling_uses_both_channels():
    # Opposite channels cancel in mono; discarding one channel would retain a tone.
    samples = array('h')
    for index in range(4800):
        value = round(9000 * math.sin(2 * math.pi * 440 * index / 48000))
        samples.extend((value, -value))
    audio = decode_audio(wav(samples.tobytes(), rate=48000, channels=2), 'wav')
    assert len(audio.pcm) == SAMPLE_RATE // 10 * 2
    assert audio.pcm == bytes(len(audio.pcm))
    assert set(audio.rhythm['envelope']) == {0}
    assert not audio.rhythm['events']


@pytest.mark.parametrize('data', [None, '', 'private audio', 1, bytearray(b'abc'), memoryview(b'abc'), b''])
def test_invalid_encoded_types_fail_before_codec_open(data, monkeypatch):
    monkeypatch.setattr(decoder.av, 'open', lambda *args, **kwargs: pytest.fail('Decoder opened'))
    with pytest.raises(AudioDecodeError) as caught:
        decode_audio(data, 'wav')
    assert caught.value.code == 'audio_size_invalid'
    assert 'private audio' not in str(caught.value)


def test_encoded_budget_rejects_before_codec_open(monkeypatch):
    monkeypatch.setattr(decoder.av, 'open', lambda *args, **kwargs: pytest.fail('Decoder opened'))
    with pytest.raises(AudioDecodeError) as caught:
        decode_audio(bytes(MAX_ENCODED_BYTES + 1), 'wav')
    assert caught.value.code == 'audio_size_invalid'


@pytest.mark.parametrize('audio_format', ['pcm', 'ogg', 'flac', '', None, [], {}])
def test_unsupported_or_malformed_declared_formats_fail_before_codec_open(audio_format, monkeypatch):
    monkeypatch.setattr(decoder.av, 'open', lambda *args, **kwargs: pytest.fail('Decoder opened'))
    with pytest.raises(AudioDecodeError) as caught:
        decode_audio(b'encoded', audio_format)
    assert caught.value.code == 'audio_format_unsupported'


@pytest.mark.parametrize('actual, declared', [
    ('wav', 'mp3'), ('wav', 'opus'), ('mp3', 'wav'), ('mp3', 'opus'),
    ('opus', 'wav'), ('opus', 'mp3'),
])
def test_mislabeled_containers_are_rejected(codec_data, actual, declared):
    with pytest.raises(AudioDecodeError):
        decode_audio(codec_data[actual], declared)


def test_ogg_vorbis_cannot_be_admitted_as_provider_opus(codec_data):
    with pytest.raises(AudioDecodeError) as caught:
        decode_audio(codec_data['vorbis'], 'opus')
    assert caught.value.code == 'audio_format_unsupported'


@pytest.mark.parametrize('audio_format', ['wav', 'mp3', 'opus'])
def test_malformed_audio_has_a_safe_decode_failure(audio_format):
    with pytest.raises(AudioDecodeError) as caught:
        decode_audio(b'private provider bytes that are not audio', audio_format)
    assert caught.value.code == 'audio_decode_failed'
    assert 'private' not in str(caught.value)


def test_empty_wav_does_not_produce_an_empty_playback_packet():
    with pytest.raises(AudioDecodeError) as caught:
        decode_audio(wav(b''), 'wav')
    assert caught.value.code == 'audio_empty'


def test_multiple_actual_audio_streams_are_rejected():
    with pytest.raises(AudioDecodeError) as caught:
        decode_audio(encoded('libopus', 'ogg', streams=2), 'opus')
    assert caught.value.code == 'audio_stream_invalid'


def test_maximum_decoded_duration_leaves_room_for_both_device_pauses():
    audio = decode_audio(wav(bytes(MAX_VOICE_FRAMES * 2)), 'wav')
    assert len(audio.pcm) // 2 == MAX_VOICE_FRAMES
    assert MAX_VOICE_FRAMES + SAMPLE_RATE * 8 // 10 == SAMPLE_RATE * 30
    assert len(audio.rhythm['envelope']) == 1460


def test_one_excess_decoded_frame_is_rejected_before_rhythm_analysis(monkeypatch):
    monkeypatch.setattr(decoder, 'analyze_speech_rhythm',
        lambda *args: pytest.fail('Overlong PCM reached analysis'))
    with pytest.raises(AudioDecodeError) as caught:
        decode_audio(wav(bytes((MAX_VOICE_FRAMES + 1) * 2)), 'wav')
    assert caught.value.code == 'audio_duration_invalid'


def test_cancelled_audio_never_opens_the_native_codec(monkeypatch):
    cancel = Event()
    cancel.set()
    monkeypatch.setattr(decoder.av, 'open', lambda *args, **kwargs: pytest.fail('Decoder opened'))
    with pytest.raises(AudioDecodeError) as caught:
        decode_audio(b'encoded', 'wav', cancel)
    assert caught.value.code == 'audio_cancelled'


def test_cancellation_during_actual_decode_discards_partial_pcm(monkeypatch):
    class CancelAfter:
        checks = 0

        def is_set(self):
            self.checks += 1
            return self.checks >= 4

    cancel = CancelAfter()
    monkeypatch.setattr(decoder, 'analyze_speech_rhythm',
        lambda *args: pytest.fail('Cancelled PCM reached analysis'))
    with pytest.raises(AudioDecodeError) as caught:
        decode_audio(wav(bytes(SAMPLE_RATE * 2)), 'wav', cancel)
    assert caught.value.code == 'audio_cancelled' and cancel.checks == 4


def test_cancelled_rhythm_result_cannot_be_published(monkeypatch):
    cancel = Event()
    analyze = decoder.analyze_speech_rhythm

    def cancelled_analysis(*args):
        rhythm = analyze(*args)
        cancel.set()
        return rhythm

    monkeypatch.setattr(decoder, 'analyze_speech_rhythm', cancelled_analysis)
    with pytest.raises(AudioDecodeError) as caught:
        decode_audio(wav(bytes(4800)), 'wav', cancel)
    assert caught.value.code == 'audio_cancelled'
