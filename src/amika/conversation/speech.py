"""Sequential sentence synthesis and owned GUI playback handshakes."""

import asyncio
from collections.abc import Mapping
from dataclasses import dataclass, field
import math
import re

from amika.audio.decode import AudioDecodeError, MAX_ENCODED_BYTES, MAX_VOICE_FRAMES, SAMPLE_RATE, decode_audio
from amika.audio.progressive_pcm import ProgressivePcmFeed
from amika.core.messages import freeze
from amika.avatar.speech_motion import validate_speech_cue
from amika.providers import ProviderError
from amika.providers.errors import ProviderCleanupError
from amika.providers.tts import FISH_PCM_SAMPLE_RATE, FishAudio
from .coordinator import StageCleanupError, StageError
from .reply_text import spoken_sentence_count


_START_BUFFER_SECONDS = .12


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
    feed: ProgressivePcmFeed | None = field(default=None, repr=False)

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
                or type(self.request_id) is not int or not 1 <= self.request_id <= 2048):
            raise ProviderError('BAD_RESPONSE')
        self.validate_audio()
        for value in (self.pause_before_ms, self.pause_after_ms):
            if type(value) not in (int, float) or not math.isfinite(value) or not 0 <= value <= 400:
                raise ProviderError('BAD_RESPONSE')
        try:
            fields = {'emotion', 'stage', 'partId', 'register'}
            if self.feed is None:
                fields.add('rhythm')
            if not isinstance(self.cue, Mapping) or set(self.cue) != fields:
                raise ValueError()
            if self.feed is None:
                rhythm = self.cue['rhythm']
                if len(rhythm['envelope']) > 4096 or len(rhythm.get('events', ())) > 2048:
                    raise ValueError()
            validation = {**self.cue, 'turnId': self.turn_id, 'speechId': self.speech_id,
                'segmentId': self.segment_id, 'startAt': 0, 'endAt': self.voice_frames / self.sample_rate}
            if self.feed is not None:
                # The streaming renderer receives its level from consumed PCM.
                validation['rhythm'] = {'step': .02, 'envelope': (0.,), 'events': ()}
            validate_speech_cue(validation)
            object.__setattr__(self, 'cue', freeze(dict(self.cue)))
        except (TypeError, ValueError, KeyError, OverflowError):
            raise ProviderError('BAD_RESPONSE') from None

    @property
    def voice_frames(self):
        return len(self.pcm) // 2 if self.feed is None else self.feed.voice_frames

    def validate_audio(self):
        if type(self.pcm) is not bytes or type(self.channels) is not int or self.channels != 1:
            raise ProviderError('BAD_RESPONSE')
        if self.feed is None:
            if (type(self.sample_rate) is not int or self.sample_rate != SAMPLE_RATE
                    or not self.pcm or len(self.pcm) % 2 or self.voice_frames > MAX_VOICE_FRAMES):
                raise ProviderError('BAD_RESPONSE')
        elif (type(self.feed) is not ProgressivePcmFeed or self.pcm or type(self.sample_rate) is not int
                or self.sample_rate != FISH_PCM_SAMPLE_RATE or self.feed.sample_rate != self.sample_rate
                or self.feed.channels != self.channels or self.feed.cancelled or not self.voice_frames):
            raise ProviderError('BAD_RESPONSE')


class _StreamCancellation:
    def __init__(self, voice, feed):
        self.voice, self.feed = voice, feed

    def is_set(self):
        return self.voice.is_set() or self.feed.cancelled

    async def wait(self):
        while not self.is_set():
            await asyncio.sleep(.02)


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
            if isinstance(provider, FishAudio) and provider.params_snapshot.get('progressivePlayback') is True:
                await self._say_progressive(provider, request, sentence)
                return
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
            await self._acknowledge(packet, sentence)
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

    def _publish_stream(self, sentence, feed):
        self.request_id += 1
        cue = {key: sentence[key] for key in ('emotion', 'stage', 'partId', 'register')}
        packet = SpeechPacket(self.command.command_id, self.command.generation, self.request_id,
            self.command.command_id + ':speech', sentence['segmentId'], b'',
            feed.sample_rate, feed.channels, sentence.get('pauseBeforeMs', 0),
            sentence.get('pauseAfterMs', 0), cue, feed=feed)
        if not self.mailbox.publish_audio(packet):
            raise ProviderError('ABORTED')
        return packet

    async def _say_progressive(self, provider, request, sentence):
        feed = ProgressivePcmFeed(sample_rate=FISH_PCM_SAMPLE_RATE, channels=1)
        cancellation = _StreamCancellation(self.mailbox.voice_cancellation, feed)
        packet = None
        awaiting_drain = False
        start_frames = math.ceil(feed.sample_rate * _START_BUFFER_SECONDS)
        remainder = b''
        try:
            events = provider.stream({**request, 'progressivePlayback': True,
                'cancel_event': cancellation}).__aiter__()
            try:
                async for event in events:
                    if cancellation.is_set():
                        raise ProviderError('ABORTED')
                    if (not isinstance(event, dict) or event.get('type') != 'audio'
                            or event.get('format') != 'pcm' or type(event.get('data')) is not bytes
                            or type(event.get('sampleRate')) is not int or event['sampleRate'] != feed.sample_rate):
                        raise AudioDecodeError('audio_stream_invalid')
                    chunk = remainder + event['data']
                    aligned = len(chunk) & ~1
                    remainder = chunk[aligned:]
                    if aligned:
                        feed.append(chunk[:aligned])
                    if packet is None and feed.voice_frames >= start_frames:
                        packet = self._publish_stream(sentence, feed)
            except (Exception, asyncio.CancelledError):
                feed.cancel()
                raise
            finally:
                try:
                    await events.aclose()
                except (Exception, asyncio.CancelledError):
                    raise StageCleanupError(events) from None
            if cancellation.is_set():
                raise ProviderError('ABORTED')
            if remainder or not feed.voice_frames:
                raise AudioDecodeError('audio_stream_invalid' if remainder else 'audio_empty')
            feed.seal()
            if packet is None:
                packet = self._publish_stream(sentence, feed)
            awaiting_drain = True
            await self._acknowledge(packet, sentence)
        except (Exception, asyncio.CancelledError):
            feed.cancel()
            if packet is not None and not awaiting_drain and not self.mailbox.is_set() \
                    and not asyncio.current_task().cancelling():
                await self._wait_playback(10)
            raise

    async def _wait_playback(self, timeout):
        try:
            played, reason = await self.mailbox.wait_audio(timeout)
        except TimeoutError:
            played, reason = False, 'playback_timeout'
            self.mailbox.mute_voice()
            self.mailbox.publish_metadata({'type': 'voice_cancel', 'code': reason})
        if reason == 'playback_cleanup_failed':
            raise StageError('CLEANUP')
        return played, reason

    async def _acknowledge(self, packet, sentence):
        played, reason = await self._wait_playback(packet.voice_frames / packet.sample_rate + 10)
        if not played:
            self.memory_complete = False
            self.reason = reason
            self.mailbox.publish_metadata({'type': 'speech_error', 'code': reason})
            return
        self.played += 1
        receipt = self.mailbox.playback_receipt(packet)
        if self.mailbox.memory_speech_context is not None and self.memory_complete:
            pcm_bytes = packet.voice_frames * 2
            if (receipt is None or receipt.get('playbackIdentity') is None
                    or len(self.memory_sentences) >= 128
                    or self._memory_bytes + pcm_bytes > 16 * 1024 * 1024):
                self.memory_complete = False
            else:
                self._memory_bytes += pcm_bytes
                self.memory_sentences.append({'text': sentence['text'], 'packet': packet, **receipt})
        self.mailbox.publish_metadata({'type': 'speech_played', 'speechId': packet.speech_id,
            'segmentId': packet.segment_id, 'requestId': packet.request_id})

    def finish(self):
        if self.mailbox.is_set():
            self.reason = self.reason or 'cancelled'
        if self.mailbox.voice_muted:
            self.reason = self.reason or 'muted'
        return {'type': 'speech_done', 'played': bool(self.played) and self.reason is None,
            'playedSegments': self.played, 'reason': self.reason or (
                'played' if self.played else 'silent' if not self.attempted else 'voice_unavailable')}
