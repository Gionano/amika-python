"""Sequential sentence synthesis and immutable GUI playback handshakes."""

import asyncio
from collections.abc import Mapping
from dataclasses import dataclass, field
import math
import re

from amika.audio.decode import AudioDecodeError, MAX_ENCODED_BYTES, MAX_VOICE_FRAMES, SAMPLE_RATE, decode_audio
from amika.core.messages import freeze
from amika.avatar.speech_motion import validate_speech_cue
from amika.providers import ProviderError
from amika.providers.errors import ProviderCleanupError
from .coordinator import StageCleanupError, StageError
from .reply_text import spoken_sentence_count


@dataclass(frozen=True)
class SpeechPacket:
    turn_id: str
    generation: int
    request_id: int
    speech_id: str
    segment_id: str
    pcm: bytes = field(repr=False)
    sample_rate: int
    channels: int
    pause_before_ms: float
    pause_after_ms: float
    cue: object = field(repr=False)

    def __post_init__(self):
        for value in (self.turn_id, self.speech_id, self.segment_id):
            if type(value) is not str or not value or len(value) > 256 or '\0' in value:
                raise ProviderError('BAD_RESPONSE')
            try:
                if len(value.encode('utf-8')) > 1024:
                    raise ProviderError('BAD_RESPONSE')
            except UnicodeError:
                raise ProviderError('BAD_RESPONSE') from None
        if (type(self.generation) is not int or not 1 <= self.generation <= 0x7fffffff
                or type(self.request_id) is not int or not 1 <= self.request_id <= 2048
                or type(self.pcm) is not bytes or not self.pcm or len(self.pcm) % 2
                or len(self.pcm) > MAX_VOICE_FRAMES * 2 or type(self.sample_rate) is not int or self.sample_rate != SAMPLE_RATE
                or type(self.channels) is not int or self.channels != 1):
            raise ProviderError('BAD_RESPONSE')
        for value in (self.pause_before_ms, self.pause_after_ms):
            if type(value) not in (int, float) or not math.isfinite(value) or not 0 <= value <= 400:
                raise ProviderError('BAD_RESPONSE')
        try:
            if not isinstance(self.cue, Mapping) or set(self.cue) != {'emotion', 'stage', 'partId', 'register', 'rhythm'}:
                raise ValueError()
            rhythm = self.cue['rhythm']
            if len(rhythm['envelope']) > 4096 or len(rhythm.get('events', ())) > 2048:
                raise ValueError()
            validate_speech_cue({**self.cue, 'turnId': self.turn_id, 'speechId': self.speech_id,
                'segmentId': self.segment_id, 'startAt': 0, 'endAt': len(self.pcm) / (2 * self.sample_rate)})
            object.__setattr__(self, 'cue', freeze(dict(self.cue)))
        except (TypeError, ValueError, KeyError, OverflowError):
            raise ProviderError('BAD_RESPONSE') from None


def playback_reason(value):
    return value if type(value) is str and re.fullmatch(r'[A-Za-z0-9_.:-]{1,64}', value) else 'playback_failed'


class SpeechSession:
    """One turn, one provider request/PCM packet at a time; no Qt references."""

    def __init__(self, command, mailbox, registry):
        self.command, self.mailbox, self.registry = command, mailbox, registry
        self.request_id = self.sentence_index = self.played = 0
        self.attempted = False
        self.reason = None
        self.queue = asyncio.Queue(maxsize=2048)
        self.memory_sentences = []
        self.memory_complete = True
        self._memory_bytes = 0

    def enqueue(self, sentence):
        try:
            self.queue.put_nowait(sentence)
        except asyncio.QueueFull:
            raise ProviderError('BAD_RESPONSE') from None

    def end_generation(self):
        self.enqueue(None)

    async def run(self):
        while True:
            sentence = await self.queue.get()
            if sentence is None:
                return
            await self.say(sentence)

    async def say(self, sentence):
        if self.mailbox.is_set():
            raise ProviderError('ABORTED')
        if self.mailbox.voice_muted:
            self.reason = 'muted'
            return
        count = spoken_sentence_count(sentence['text'])
        if not count:
            return
        index = self.sentence_index
        self.sentence_index += count
        self.attempted = True
        iterator = None
        try:
            provider = self.registry.get('tts')
            if provider is None:
                self.reason = 'voice_unconfigured'
                self.mailbox.publish_metadata({'type': 'speech_error', 'code': self.reason})
                return
            request = {'text': sentence['text'], 'emotion': sentence['emotion'],
                'sentenceIndex': index, 'cancel_event': self.mailbox.voice_cancellation}
            if sentence.get('speechEmotion'):
                request['speechEmotion'] = sentence['speechEmotion']
            iterator = provider.stream(request).__aiter__()
            data, audio_format = bytearray(), None
            async for event in iterator:
                if self.mailbox.voice_cancellation.is_set():
                    raise ProviderError('ABORTED')
                if not isinstance(event, dict) or event.get('type') != 'audio' or type(event.get('data')) is not bytes:
                    raise ProviderError('BAD_RESPONSE')
                if audio_format is not None and audio_format != event.get('format'):
                    raise ProviderError('BAD_RESPONSE')
                audio_format = event.get('format')
                if len(data) + len(event['data']) > MAX_ENCODED_BYTES:
                    raise AudioDecodeError('audio_size_invalid')
                data.extend(event['data'])
            owner = iterator
            iterator = None
            try:
                await owner.aclose()
            except (Exception, asyncio.CancelledError):
                raise StageCleanupError(owner) from None
            decoding = asyncio.create_task(asyncio.to_thread(decode_audio, bytes(data), audio_format,
                self.mailbox.voice_cancellation))
            try:
                decoded = await asyncio.shield(decoding)
            except asyncio.CancelledError:
                # The decoder owns its input until the bounded thread has exited.
                self.mailbox.mute_voice()
                try:
                    await decoding
                except Exception:
                    pass
                raise
            if self.mailbox.voice_cancellation.is_set():
                raise ProviderError('ABORTED')
            self.request_id += 1
            cue = freeze({key: sentence[key] for key in ('emotion', 'stage', 'partId', 'register')})
            cue = freeze({**cue, 'rhythm': decoded.rhythm})
            packet = SpeechPacket(self.command.command_id, self.command.generation, self.request_id,
                self.command.command_id + ':speech', sentence['segmentId'], decoded.pcm,
                decoded.sample_rate, decoded.channels, sentence.get('pauseBeforeMs', 0),
                sentence.get('pauseAfterMs', 0), cue)
            if not self.mailbox.publish_audio(packet):
                raise ProviderError('ABORTED')
            timeout = len(packet.pcm) / (2 * packet.sample_rate) + 10
            try:
                played, reason = await self.mailbox.wait_audio(timeout)
            except TimeoutError:
                played, reason = False, 'playback_timeout'
                self.mailbox.mute_voice()
                self.mailbox.publish_metadata({'type': 'voice_cancel', 'code': reason})
            if reason == 'playback_cleanup_failed':
                raise StageError('CLEANUP')
            if played:
                self.played += 1
                receipt = self.mailbox.playback_receipt(packet)
                if self.mailbox.memory_speech_context is None:
                    pass
                elif (receipt is None or receipt.get('playbackIdentity') is None
                        or len(self.memory_sentences) >= 128
                        or self._memory_bytes + len(packet.pcm) > 16 * 1024 * 1024):
                    self.memory_complete = False
                elif self.memory_complete:
                    self._memory_bytes += len(packet.pcm)
                    self.memory_sentences.append({'text': sentence['text'], 'packet': packet, **receipt})
                self.mailbox.publish_metadata({'type': 'speech_played', 'speechId': packet.speech_id,
                    'segmentId': packet.segment_id, 'requestId': packet.request_id})
            else:
                self.memory_complete = False
                self.reason = reason
                self.mailbox.publish_metadata({'type': 'speech_error', 'code': reason})
        except StageCleanupError:
            raise
        except ProviderCleanupError as error:
            raise StageCleanupError(error.owner) from None
        except StageError:
            raise
        except asyncio.CancelledError:
            self.memory_complete = False
            raise
        except Exception as error:
            self.memory_complete = False
            if self.mailbox.is_set():
                raise ProviderError('ABORTED') from None
            self.reason = 'muted' if self.mailbox.voice_muted else (
                error.code if isinstance(error, AudioDecodeError) else 'tts_failed')
            self.mailbox.publish_metadata({'type': 'speech_error', 'code': self.reason})
        finally:
            if iterator is not None:
                try:
                    await iterator.aclose()
                except (Exception, asyncio.CancelledError):
                    raise StageCleanupError(iterator) from None

    def finish(self):
        if self.mailbox.is_set():
            self.reason = self.reason or 'cancelled'
        if self.mailbox.voice_muted:
            self.reason = self.reason or 'muted'
        return {'type': 'speech_done', 'played': bool(self.played) and self.reason is None,
            'playedSegments': self.played, 'reason': self.reason or (
                'played' if self.played else 'silent' if not self.attempted else 'voice_unavailable')}
