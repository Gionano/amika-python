"""Bounded native PTT transcription on the I/O worker; no microphone ownership."""

import asyncio
from collections.abc import Mapping
from dataclasses import dataclass, field
from io import BytesIO
import math
import time
import wave

from amika.core.messages import Command
from amika.providers import ProviderError
from amika.providers.errors import ProviderCleanupError
from amika.providers.transport import ByteClock, bounded_wait
from .automation import Cancellation
from .coordinator import StageCleanupError
from .reply_parser import utf16_length


SAMPLE_RATE = 16000
MIN_PCM_BYTES = 12800
MAX_PCM_BYTES = 960000
MAX_TRANSCRIPT_BYTES = 32768
MAX_SEGMENTS = 128
STT_TIMEOUT_SECONDS = 30.0
NO_SPEECH_THRESHOLD = .5
HALLUCINATIONS = ('terima kasih.', 'terima kasih', 'terima kasih banyak.',
    'thank you.', 'thank you', 'subscribe.', 'subscribe ya.', 'halo.', 'halo', 'sampai jumpa.')
_JS_WHITESPACE = ' \t\r\n\v\f\u00a0\u1680\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007\u2008\u2009\u200a\u2028\u2029\u202f\u205f\u3000\ufeff'


def _pcm(command):
    if (type(command) is not Command or command.operation != 'voice_input'
            or type(command.command_id) is not str or not command.command_id
            or len(command.command_id) > 128 or '\0' in command.command_id
            or type(command.generation) is not int or not 1 <= command.generation <= 0x7fffffff
            or set(command.payload) != {'pcm'} or type(command.payload['pcm']) is not bytes
            or not MIN_PCM_BYTES <= len(command.payload['pcm']) <= MAX_PCM_BYTES
            or len(command.payload['pcm']) % 2):
        raise ProviderError('BAD_REQUEST')
    try:
        command.command_id.encode('utf-8')
    except UnicodeError:
        raise ProviderError('BAD_REQUEST') from None
    return command.payload['pcm']


def _wav(pcm):
    data = BytesIO()
    with wave.open(data, 'wb') as output:
        output.setnchannels(1)
        output.setsampwidth(2)
        output.setframerate(SAMPLE_RATE)
        output.writeframes(pcm)
    return data.getvalue()


def _finite(value):
    if type(value) not in (int, float):
        return False
    try:
        return math.isfinite(value)
    except OverflowError:
        return False


def admitted_transcript(response):
    if not isinstance(response, Mapping) or type(response.get('text')) is not str:
        raise ProviderError('BAD_RESPONSE')
    raw = response['text']
    try:
        if len(raw.encode('utf-8')) > MAX_TRANSCRIPT_BYTES or '\0' in raw:
            raise ValueError()
    except (ValueError, UnicodeError):
        raise ProviderError('BAD_RESPONSE') from None
    segments = response.get('segments')
    if segments is not None:
        if (not isinstance(segments, (list, tuple)) or len(segments) > MAX_SEGMENTS
                or any(not isinstance(segment, Mapping) for segment in segments)):
            raise ProviderError('BAD_RESPONSE')
        probabilities = [segment.get('noSpeechProb') for segment in segments]
        if probabilities and all(_finite(value) for value in probabilities):
            mean = sum(value / len(probabilities) for value in probabilities)
            if mean > NO_SPEECH_THRESHOLD:
                return ''
    text = raw.strip(_JS_WHITESPACE)
    if text.lower() in HALLUCINATIONS or utf16_length(text) < 3:
        return ''
    return text


@dataclass(frozen=True)
class TranscriptResult:
    command_id: str
    generation: int
    text: str = field(default='', repr=False)
    state: str = 'failed'
    code: str | None = None
    retained_owners: tuple = field(default=(), repr=False)

    def __post_init__(self):
        object.__setattr__(self, 'retained_owners', tuple(self.retained_owners))


class SpeechInputService:
    """Only Python service state crosses the worker boundary; failed owners persist."""

    def __init__(self, registry_factory):
        self.registry_factory = registry_factory
        self.cancellation = Cancellation()
        self.retained_owners = []
        self.cleanup_failed = False
        self.active = False

    def _record(self, result):
        if result.code == 'CLEANUP':
            self.cleanup_failed = True
            for owner in result.retained_owners:
                if not any(owner is previous for previous in self.retained_owners):
                    self.retained_owners.append(owner)
        return result

    async def handle(self, command):
        command_id, generation = getattr(command, 'command_id', ''), getattr(command, 'generation', 0)
        if self.cleanup_failed:
            return TranscriptResult(command_id, generation, state='failed', code='CLEANUP',
                retained_owners=tuple(self.retained_owners))
        if self.active:
            return TranscriptResult(command_id, generation, state='failed', code='BUSY')
        self.active = True
        registry = None
        owners = []
        text, state, code = '', 'failed', 'BAD_REQUEST'
        cancelled = self.cancellation
        try:
            pcm = _pcm(command)
            if cancelled.is_set():
                raise ProviderError('ABORTED')
            registry = self.registry_factory()
            provider = registry.get('stt')
            if provider is None:
                state, code = 'unavailable', 'UNCONFIGURED'
            else:
                request = {'audio': _wav(pcm), 'mime': 'audio/wav', 'filename': 'audio.wav',
                    'cancel_event': cancelled, '_nativeCleanup': True,
                    'timeouts': {'firstByteMs': STT_TIMEOUT_SECONDS * 1000,
                        'idleMs': STT_TIMEOUT_SECONDS * 1000, 'totalMs': STT_TIMEOUT_SECONDS * 1000}}
                clock = ByteClock(request['timeouts'], time.perf_counter() + STT_TIMEOUT_SECONDS)
                response = await bounded_wait(provider.transcribe(request), clock, cancelled, strict_cleanup=True)
                if cancelled.is_set():
                    raise ProviderError('ABORTED')
                text = admitted_transcript(response)
                state, code = 'completed', None
        except (ProviderCleanupError, StageCleanupError) as error:
            owners.append(error.owner)
            state, code = 'failed', 'CLEANUP'
        except ProviderError as error:
            state, code = ('cancelled' if error.code == 'ABORTED' else 'failed'), error.code
        except asyncio.CancelledError:
            state, code = 'cancelled', 'ABORTED'
        except Exception:
            state, code = 'failed', 'INTERNAL'
        finally:
            if registry is not None and not any(registry is owner for owner in owners):
                try:
                    await registry.aclose()
                except (ProviderCleanupError, StageCleanupError) as error:
                    if not any(error.owner is owner for owner in owners):
                        owners.append(error.owner)
                except (Exception, asyncio.CancelledError):
                    owners.append(registry)
            if owners:
                text, state, code = '', 'failed', 'CLEANUP'
            elif cancelled.is_set() and code is None:
                text, state, code = '', 'cancelled', 'ABORTED'
            result = self._record(TranscriptResult(command_id, generation,
                text if state == 'completed' else '', state, code, tuple(owners)))
            self.active = False
        return result
