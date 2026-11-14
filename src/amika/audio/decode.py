"""Bounded provider audio decoding and rhythm preparation on an I/O worker."""

from array import array
from dataclasses import dataclass, field
from io import BytesIO
import sys

import av

from amika.avatar.speech_motion import analyze_speech_rhythm


SAMPLE_RATE = 24000
MAX_ENCODED_BYTES = 8 * 1024 * 1024
MAX_VOICE_FRAMES = SAMPLE_RATE * 292 // 10  # Leave room for two 400 ms pauses.


class AudioDecodeError(ValueError):
    def __init__(self, code='audio_decode_failed'):
        self.code = code
        super().__init__('Provider audio cannot be admitted for native playback.')


@dataclass(frozen=True)
class DecodedAudio:
    pcm: bytes = field(repr=False)
    sample_rate: int = SAMPLE_RATE
    channels: int = 1
    rhythm: object = field(default=None, repr=False)


def decode_audio(data, audio_format, cancel_event=None):
    if type(data) is not bytes or not data or len(data) > MAX_ENCODED_BYTES:
        raise AudioDecodeError('audio_size_invalid')
    formats = {'mp3': 'mp3', 'wav': 'wav', 'opus': 'ogg'}
    if type(audio_format) is not str or audio_format not in formats:
        raise AudioDecodeError('audio_format_unsupported')
    pcm = bytearray()
    def cancelled():
        if cancel_event is not None and cancel_event.is_set():
            raise AudioDecodeError('audio_cancelled')
    def append(frames):
        for frame in frames:
            cancelled()
            if len(pcm) // 2 + frame.samples > MAX_VOICE_FRAMES:
                raise AudioDecodeError('audio_duration_invalid')
            pcm.extend(bytes(frame.planes[0])[:frame.samples * 2])
    try:
        cancelled()
        with av.open(BytesIO(data), mode='r', format=formats[audio_format]) as source:
            if len(source.streams.audio) != 1 or source.streams.video:
                raise AudioDecodeError('audio_stream_invalid')
            codec = source.streams.audio[0].codec_context.name
            if (audio_format == 'opus' and codec != 'opus'
                    or audio_format == 'mp3' and not codec.startswith('mp3')):
                raise AudioDecodeError('audio_format_unsupported')
            resampler = av.AudioResampler(format='s16', layout='mono', rate=SAMPLE_RATE)
            for frame in source.decode(source.streams.audio[0]):
                cancelled()
                append(resampler.resample(frame))
            append(resampler.resample(None))
        if not pcm:
            raise AudioDecodeError('audio_empty')
        samples = array('h')
        samples.frombytes(pcm)
        if sys.byteorder != 'little':
            samples.byteswap()
        cancelled()
        rhythm = analyze_speech_rhythm([[value / 32768 for value in samples]], SAMPLE_RATE)
        cancelled()
        return DecodedAudio(bytes(pcm), rhythm=rhythm)
    except AudioDecodeError:
        raise
    except Exception:
        raise AudioDecodeError() from None
