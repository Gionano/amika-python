"""Bounded native typed-chat commands and coalesced worker-to-GUI delivery."""

import asyncio
import json
import math
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from threading import Lock

from amika.core.messages import Command, freeze
from amika.conversation.coordinator import StageCleanupError, StageError, generate_conversation
from amika.conversation.speech import SpeechPacket, SpeechSession, playback_reason
from amika.providers import ProviderError, ProviderRegistry
from amika.providers.errors import ProviderCleanupError
from amika.settings.service import SettingsService


MAX_INPUT_BYTES = 32768
MAX_REPLY_BYTES = 65536
MAX_CONTEXT_BYTES = 262144
MAX_CONTEXT_TURNS = 16
MAX_METADATA_BYTES = 524288
MAX_METADATA_EVENTS = 2048
MAX_COMMENTARY_BYTES = 4000
MAX_COMMENTARY_CHARACTERS = 1000
STATES = frozenset({"streaming", "completed", "cancelled", "failed"})


def text_bytes(value, maximum):
    if type(value) is not str or "\0" in value:
        raise ProviderError("BAD_REQUEST")
    try:
        size = len(value.encode("utf-8"))
    except UnicodeError:
        raise ProviderError("BAD_REQUEST") from None
    if size > maximum:
        raise ProviderError("BAD_REQUEST")
    return size


def _guidance_deadline(value):
    if type(value) not in (int, float):
        raise ProviderError('BAD_REQUEST')
    try:
        number = float(value)
    except (ValueError, OverflowError):
        raise ProviderError('BAD_REQUEST') from None
    if not math.isfinite(number) or number < 0:
        raise ProviderError('BAD_REQUEST')
    return number


def _has_guidance(value):
    if not isinstance(value, Mapping):
        return False
    hint, plan = value.get('hint'), value.get('plan', ())
    return (type(hint) is str and bool(hint.strip()) or type(plan) in (tuple, list)
        and any(type(item) is str and item.strip() for item in plan))


def chat_command(turn_id, generation, messages, *, voice=False, guidance=None, vision=None,
                 guidance_deadline=None):
    payload = {"messages": messages, "voice": voice}
    if guidance is not None:
        payload['guidance'] = guidance
    if guidance_deadline is not None:
        payload['guidanceDeadline'] = _guidance_deadline(guidance_deadline)
    if vision is not None:
        from amika.vision.chat_snapshot import normalize_chat_vision
        payload['vision'] = normalize_chat_vision(vision)
    command = Command("text_chat", turn_id, generation, payload)
    command_messages(command)
    return command


def proactive_command(turn_id, generation, history, *, reason, topic, cue, guidance, guidance_deadline=None):
    payload = {'messages': history, 'voice': True, 'reason': reason, 'topic': topic,
        'cue': cue, 'guidance': guidance}
    if guidance_deadline is not None:
        payload['guidanceDeadline'] = _guidance_deadline(guidance_deadline)
    command = Command('proactive_chat', turn_id, generation, payload)
    command_messages(command)
    return command


def vision_commentary_command(turn_id, generation, text, emotion='netral', speech_emotion=None):
    """Speak already approved visual commentary without a synthetic user turn."""
    payload = {'text': text, 'emotion': emotion, 'voice': True}
    if speech_emotion is not None:
        payload['speechEmotion'] = speech_emotion
    command = Command('vision_commentary', turn_id, generation, payload)
    command_messages(command)
    return command


def command_messages(command):
    if type(command) is Command and command.operation == 'vision_commentary':
        from amika.providers.speech_text import AVATAR_TAGS, FISH_EMOTIONS
        from .reply_parser import utf16_length
        from .reply_text import spoken_sentence_count
        if (type(command.command_id) is not str or not command.command_id
                or len(command.command_id) > 128 or '\0' in command.command_id
                or type(command.generation) is not int or not 1 <= command.generation <= 0x7fffffff
                or set(command.payload) not in ({'text', 'emotion', 'voice'},
                    {'text', 'emotion', 'speechEmotion', 'voice'})
                or command.payload['voice'] is not True
                or type(command.payload['emotion']) is not str or command.payload['emotion'] not in AVATAR_TAGS
                or 'speechEmotion' in command.payload and (type(command.payload['speechEmotion']) is not str
                    or command.payload['speechEmotion'] not in FISH_EMOTIONS)):
            raise ProviderError('BAD_REQUEST')
        text = command.payload['text']
        text_bytes(command.command_id, 512)
        text_bytes(text, MAX_COMMENTARY_BYTES)
        if (utf16_length(text) > MAX_COMMENTARY_CHARACTERS or not text.strip()
                or any(ord(char) == 127 or ord(char) < 32 and char not in '\r\n\t' for char in text)
                or not spoken_sentence_count(text)):
            raise ProviderError('BAD_REQUEST')
        return []
    keys = set(command.payload) - {'guidanceDeadline'} if type(command) is Command else set()
    if (type(command) is not Command or command.operation not in ('text_chat', 'proactive_chat')
            or type(command.command_id) is not str or not command.command_id
            or len(command.command_id) > 128 or "\0" in command.command_id
            or type(command.generation) is not int or not 1 <= command.generation <= 0x7fffffff
            or (command.operation == 'text_chat' and keys not in (
                {'messages'}, {'messages', 'voice'}, {'messages', 'voice', 'guidance'},
                {'messages', 'vision'}, {'messages', 'voice', 'vision'},
                {'messages', 'voice', 'guidance', 'vision'}))
            or (command.operation == 'proactive_chat' and (keys != {
                'messages', 'voice', 'reason', 'topic', 'cue', 'guidance'} or command.payload['voice'] is not True))
            or type(command.payload.get('voice', False)) is not bool):
        raise ProviderError("BAD_REQUEST")
    proactive = command.operation == 'proactive_chat'
    if 'vision' in command.payload:
        from amika.vision.chat_snapshot import normalize_chat_vision
        normalize_chat_vision(command.payload['vision'])
    if proactive:
        if command.payload['reason'] not in ('idle', 'reflection'):
            raise ProviderError('BAD_REQUEST')
        for key, maximum in (('topic', 800), ('cue', 4800)):
            text_bytes(command.payload[key], maximum)
        if not command.payload['cue'].strip():
            raise ProviderError('BAD_REQUEST')
    if 'guidance' in command.payload:
        guidance = command.payload['guidance']
        if not isinstance(guidance, Mapping) or set(guidance) - {'hint', 'plan'}:
            raise ProviderError('BAD_REQUEST')
        text_bytes(guidance.get('hint', ''), 6400)
        plan = guidance.get('plan', ())
        if type(plan) is not tuple or len(plan) > 8:
            raise ProviderError('BAD_REQUEST')
        for item in plan:
            text_bytes(item, 1200)
    if 'guidanceDeadline' in command.payload:
        _guidance_deadline(command.payload['guidanceDeadline'])
        if not _has_guidance(command.payload.get('guidance')) and not proactive:
            raise ProviderError('BAD_REQUEST')
    values = command.payload["messages"]
    if (not isinstance(values, tuple) or not (0 if proactive else 1) <= len(values) <= 2 * MAX_CONTEXT_TURNS + 1
            or not proactive and (not isinstance(values[-1], Mapping) or values[-1].get('role') != 'user')):
        raise ProviderError("BAD_REQUEST")
    result, total = [], 0
    for index, message in enumerate(values):
        role = message.get('role') if isinstance(message, Mapping) else None
        if (not isinstance(message, Mapping) or set(message) != {"role", "content"}
                or role not in ('user', 'assistant')
                or role == 'user' and index and values[index - 1]['role'] == 'user'):
            raise ProviderError("BAD_REQUEST")
        text = message["content"]
        total += text_bytes(text, MAX_INPUT_BYTES if role == "user" else MAX_REPLY_BYTES)
        if not text.strip() or total > MAX_CONTEXT_BYTES:
            raise ProviderError("BAD_REQUEST")
        result.append({"role": role, "content": text})
    return result


@dataclass(frozen=True)
class StreamUpdate:
    turn_id: str
    generation: int
    sequence: int
    delta: str = field(repr=False)
    state: str = "streaming"
    code: str | None = None
    metadata: tuple = field(default=(), repr=False)
    audio: tuple = field(default=(), repr=False)


class VoiceCancellation:
    def __init__(self, mailbox):
        self.mailbox = mailbox

    def is_set(self):
        return self.mailbox.is_set() or self.mailbox.voice_muted

    async def wait(self):
        await self.mailbox._voice_event.wait()


class StreamMailbox:
    """One turn, one bounded text buffer, one terminal event; no Qt work here."""

    def __init__(self, command):
        command_messages(command)
        self.turn_id, self.generation = command.command_id, command.generation
        self._lock = Lock()
        self._pending = []
        self._metadata = []
        self._metadata_bytes = self._metadata_count = 0
        self._bytes = 0
        self._sequence = 0
        self._terminal = None
        self._terminal_delivered = False
        self._cancelled = False
        self.cleanup_confirmed = None
        self.retained_owners = []
        self._loop = self._event = None
        self.voice_cancellation = VoiceCancellation(self)
        self._voice_muted = False
        self._voice_event = self._audio_event = None
        self._audio = self._expected_audio = self._audio_result = None
        self._last_audio = 0
        self._audio_delivered = False
        self._voice_enabled = command.payload.get('voice', False)
        self._admitted_audio = None
        self._audio_claimed = False
        self.playback_evidence = []
        self._playback_receipts = {}
        self.memory_runtime = self.memory_context = self.memory_speech_context = None
        self.memory_consumed = False
        self.guidance_deadline = command.payload.get('guidanceDeadline')
        self._guidance_active = command.operation == 'proactive_chat' and self.guidance_deadline is not None
        self.guidance_consumed = self._guidance_active
        self._guidance_invalidated = False
        self._guidance_expired = False
        self._guidance_timer = None
        self.vision_exchange = None
        self._vision_dependencies = ()
        self._vision_context_published = False
        self._vision_background_published = False
        self._vision_invalidated_sources = set()
        self._vision_invalidated_background_sources = set()
        self._vision_context_deadline = None
        if command.payload.get('vision') is not None:
            from amika.vision.exchange import VisionExchange
            self.vision_exchange = VisionExchange(self.turn_id, self.generation)

    def bind(self):
        loop = asyncio.get_running_loop()
        with self._lock:
            if self._loop is not None:
                raise RuntimeError("The text stream already has a worker owner.")
            self._loop, self._event = loop, asyncio.Event()
            self._voice_event, self._audio_event = asyncio.Event(), asyncio.Event()
            if self._cancelled:
                self._event.set()
                self._voice_event.set()
            elif self._voice_muted:
                self._voice_event.set()
        if self.vision_exchange is not None:
            self.vision_exchange.bind()
        if self._guidance_active:
            self._arm_guidance_deadline()
            self.is_set()

    def is_set(self):
        if (self.memory_consumed and self.memory_runtime is not None
                and not self.memory_runtime.current(self.memory_context)):
            self.cancel()
        with self._lock:
            expired = (self._guidance_active and self.guidance_deadline is not None
                and time.monotonic() >= self.guidance_deadline)
            retired = self._guidance_invalidated and self.guidance_consumed
            if expired:
                self._guidance_expired = True
            refresh = (expired or retired) and not self._cancelled
        if refresh:
            self.cancel()
        with self._lock:
            return self._cancelled

    def _arm_guidance_deadline(self):
        if self._loop is None or self.guidance_deadline is None or self._guidance_timer is not None:
            return
        delay = max(0, self.guidance_deadline - time.monotonic())
        self._guidance_timer = self._loop.call_later(delay, self._expire_guidance)

    def _expire_guidance(self):
        self._guidance_timer = None
        if not self.is_set():
            self._arm_guidance_deadline()

    def consume_guidance(self):
        """Deep request admission checks visual expiry on its owning worker."""
        with self._lock:
            if self._cancelled or self._terminal is not None:
                return False
            retired = self._guidance_invalidated
            if not retired:
                self.guidance_consumed = True
                self._guidance_active = self.guidance_deadline is not None
        if retired:
            self.cancel()
            return False
        if self.is_set():
            return False
        self._arm_guidance_deadline()
        return True

    def invalidate_guidance(self):
        """Fence pending source-bound guidance before any deep-stage consumption."""
        with self._lock:
            self._guidance_invalidated = True
            used = self.guidance_consumed
        if used:
            self.cancel()
        return used

    async def wait(self):
        if self._event is None:
            raise RuntimeError("Bind cancellation on the owning worker first.")
        if not self.is_set():
            await self._event.wait()

    @property
    def vision_dependencies(self):
        with self._lock:
            return self._vision_dependencies

    @property
    def vision_context_published(self):
        with self._lock:
            return self._vision_context_published

    def publish_vision_dependencies(self, sources):
        """Publish the source fence before inspection or reply request generation."""
        if self.is_set():
            return False
        if (type(sources) not in (tuple, list) or len(sources) > 2
                or any(type(source) is not str or source not in ('screen', 'webcam') for source in sources)
                or len(set(sources)) != len(sources)):
            raise ProviderError('BAD_REQUEST')
        sources = tuple(source for source in ('screen', 'webcam') if source in sources)
        with self._lock:
            if self._cancelled or self._terminal is not None:
                return False
            if self.vision_exchange is None or self._vision_context_published:
                raise ProviderError('BAD_REQUEST')
            self._vision_dependencies = sources
            return True

    def publish_vision_context(self, *, background=False):
        """Fence descriptions against subsequent GUI selection invalidation."""
        if self.is_set():
            return False
        if type(background) is not bool:
            raise ProviderError('BAD_REQUEST')
        with self._lock:
            if self._cancelled or self._terminal is not None:
                return False
            if self.vision_exchange is None or self._vision_context_published:
                raise ProviderError('BAD_REQUEST')
            if background and ((self._vision_context_deadline is not None
                    and time.monotonic() >= self._vision_context_deadline)
                    or self._vision_invalidated_background_sources.intersection(self._vision_dependencies)):
                return False
            self._vision_context_published = True
            self._vision_background_published = background
            return True

    def invalidate_background_context(self, source=None):
        """Retire automatic descriptions without cancelling requested inspections."""
        if source is not None and (type(source) is not str or source not in ('screen', 'webcam')):
            raise ProviderError('BAD_REQUEST')
        with self._lock:
            if source is None:
                self._vision_context_deadline = 0
            else:
                self._vision_invalidated_background_sources.add(source)
            cancel_reply = self._vision_background_published and (source is None or source in self._vision_dependencies)
        if cancel_reply:
            self.cancel()
        return cancel_reply

    def invalidate_vision_source(self, source):
        """Retire a selection atomically with publication of its observations."""
        if type(source) is not str or source not in ('screen', 'webcam'):
            raise ProviderError('BAD_REQUEST')
        with self._lock:
            self._vision_invalidated_sources.add(source)
            cancel_reply = self._vision_context_published and source in self._vision_dependencies
        if cancel_reply:
            self.cancel()
        # The GUI still retires history and speech after the terminal was drained.
        return cancel_reply

    def publish_visual_context(self, value, *, background=False):
        """Admit context and dependencies under the same source retirement lock."""
        from amika.vision.visual_context import normalize_visual_context
        if self.is_set():
            raise ProviderError('ABORTED')
        context = normalize_visual_context(value)
        if type(background) is not bool or context is not None and background == context['requested']:
            raise ProviderError('BAD_REQUEST')
        with self._lock:
            if self._cancelled or self._terminal is not None:
                raise ProviderError('ABORTED')
            if self.vision_exchange is None or self._vision_context_published:
                raise ProviderError('BAD_REQUEST')
            if background and self._vision_context_deadline is not None and (
                    time.monotonic() >= self._vision_context_deadline):
                context = None
            if context is not None:
                sources = []
                for item in context['sources']:
                    if background and item['source'] in self._vision_invalidated_background_sources:
                        continue
                    if item['source'] in self._vision_invalidated_sources:
                        if background:
                            continue
                        if item['status'] == 'fresh':
                            item = {'source': item['source'], 'status': 'retired'}
                    sources.append(item)
                context = freeze({'requested': context['requested'], 'sources': sources}) if sources else None
            self._vision_dependencies = tuple(item['source'] for item in context['sources']) if context else ()
            self._vision_context_published = True
            self._vision_background_published = background and context is not None
            return context

    def set_vision_context_deadline(self, seconds):
        """Attach an absolute monotonic expiry; GUI clocks never enter the worker."""
        if seconds is not None and (type(seconds) not in (int, float) or not math.isfinite(seconds) or seconds < 0):
            raise ProviderError('BAD_REQUEST')
        with self._lock:
            if self._cancelled or self._terminal is not None:
                return False
            if self.vision_exchange is None or self._vision_context_published:
                raise ProviderError('BAD_REQUEST')
            self._vision_context_deadline = seconds
            return True

    @property
    def vision_context_deadline(self):
        with self._lock:
            return self._vision_context_deadline

    def background_context_current(self, source=None):
        if self.is_set():
            return False
        with self._lock:
            return (not self._cancelled and (self._vision_context_deadline is None
                    or time.monotonic() < self._vision_context_deadline)
                    and source not in self._vision_invalidated_sources
                    and source not in self._vision_invalidated_background_sources)

    def cancel(self):
        with self._lock:
            if self._terminal_delivered and not (self._guidance_expired
                    or self._guidance_invalidated and self.guidance_consumed):
                return False
            self._cancelled = True
            self._pending.clear()
            self._metadata.clear()
            self._audio = None
            self._audio_result = (False, 'cancelled')
            if self._terminal is not None and self._terminal[1] != "CLEANUP":
                self._terminal = ("cancelled", "ABORTED")
            loop, event = self._loop, self._event
        if self.vision_exchange is not None:
            self.vision_exchange.cancel()
        if loop is not None and not loop.is_closed():
            try:
                loop.call_soon_threadsafe(event.set)
                loop.call_soon_threadsafe(self._voice_event.set)
                loop.call_soon_threadsafe(self._audio_event.set)
            except RuntimeError:
                pass  # The already-retired worker cannot publish another delta.
        return True

    @property
    def voice_muted(self):
        with self._lock:
            return self._voice_muted

    def mute_voice(self):
        with self._lock:
            self._voice_muted = True
            self._audio = None
            self._audio_result = (False, 'muted')
            loop = self._loop
        if loop is not None and not loop.is_closed():
            for event in (self._voice_event, self._audio_event):
                try:
                    loop.call_soon_threadsafe(event.set)
                except RuntimeError:
                    pass

    def publish_audio(self, packet):
        if self.is_set():
            return False
        if (type(packet) is not SpeechPacket or (packet.turn_id, packet.generation) != (self.turn_id, self.generation)
                or type(packet.request_id) is not int or not 1 <= packet.request_id <= 2048):
            raise ProviderError('BAD_RESPONSE')
        packet.validate_audio()
        with self._lock:
            if not self._voice_enabled:
                raise ProviderError('BAD_RESPONSE')
            if self._cancelled or self._voice_muted or self._terminal is not None:
                return False
            if self._expected_audio is not None or packet.request_id <= self._last_audio or self._audio_event is None:
                raise ProviderError('BAD_RESPONSE')
            self._expected_audio = packet.request_id
            self._last_audio = packet.request_id
            self._audio_delivered = False
            self._admitted_audio, self._audio_claimed = packet, False
            self._audio_result = None
            self._audio_event.clear()
            self._audio = packet
            return True

    def claim_audio(self, packet):
        """One GUI claim for the exact currently delivered worker packet."""
        if self.is_set():
            return False
        with self._lock:
            if (not self._voice_enabled or self._cancelled or self._voice_muted
                    or not self._audio_delivered or self._audio_claimed
                    or packet is not self._admitted_audio or self._audio_result is not None):
                return False
            self._audio_claimed = True
            return True

    def audio_result(self, request_id, played, reason, *, evidence=None, playback_identity=None):
        if self.is_set():
            return False
        with self._lock:
            if (type(request_id) is not int or self._expected_audio != request_id
                    or not self._audio_delivered or self._audio_result is not None
                    or type(played) is not bool):
                return False
            reason = playback_reason(reason)
            if played and (not self._audio_claimed or reason != 'played' or self._cancelled or self._voice_muted):
                return False
            if played and self._admitted_audio.feed is not None:
                _, sealed, cancelled = self._admitted_audio.feed.state()
                if not sealed or cancelled:
                    return False
            self._audio_result = (played, reason)
            if played and evidence is not None:
                self.playback_evidence.append(freeze(dict(evidence)))
                self._playback_receipts[request_id] = {
                    'evidence': freeze(dict(evidence)), 'playbackIdentity': playback_identity}
            loop = self._loop
        if loop is not None and not loop.is_closed():
            try:
                loop.call_soon_threadsafe(self._audio_event.set)
            except RuntimeError:
                pass
        return True

    def playback_receipt(self, packet):
        """Return only the receipt admitted for this exact owned packet request."""
        with self._lock:
            return self._playback_receipts.pop(packet.request_id, None)

    def consume_memory(self, context):
        with self._lock:
            if self._cancelled or self.memory_runtime is None or not self.memory_runtime.current(context):
                return False
            self.memory_context = context
            self.memory_consumed = True
        return not self.is_set()

    async def wait_audio(self, timeout):
        try:
            await asyncio.wait_for(self._audio_event.wait(), timeout)
            with self._lock:
                return self._audio_result or (False, 'playback_failed')
        finally:
            with self._lock:
                self._expected_audio = self._audio = None
                self._admitted_audio = None

    def publish(self, delta):
        if self.is_set():
            return False
        try:
            size = text_bytes(delta, MAX_REPLY_BYTES)
        except ProviderError:
            raise ProviderError("BAD_RESPONSE") from None
        with self._lock:
            if self._cancelled or self._terminal is not None:
                return False
            if self._bytes + size > MAX_REPLY_BYTES:
                raise ProviderError("BAD_RESPONSE")
            self._bytes += size
            if delta:
                # A fast provider cannot create an unbounded queued Qt signal list.
                self._pending.append(delta)
            return True

    def finish(self, state, code=None):
        self.is_set()
        if state not in STATES - {"streaming"}:
            raise ValueError("A terminal chat state is required.")
        with self._lock:
            if self._terminal is not None:
                return
            self._terminal = (("cancelled", "ABORTED")
                if self._cancelled and code != "CLEANUP" else (state, code))
        if self._guidance_timer is not None:
            self._guidance_timer.cancel()
            self._guidance_timer = None

    def publish_metadata(self, event):
        if self.is_set():
            return False
        if not isinstance(event, Mapping) or event.get('type') not in (
                'emotion', 'segment_start', 'segment_end', 'sentence', 'reply_metadata',
                'reply_part', 'stage_error', 'conversation_done', 'generation_progress',
                'speech_error', 'speech_played', 'speech_done', 'voice_cancel', 'guidance_consumed'):
            raise ProviderError('BAD_RESPONSE')
        try:
            snapshot = freeze(dict(event))
            size = len(json.dumps(dict(snapshot), ensure_ascii=False, allow_nan=False).encode('utf-8'))
        except (TypeError, ValueError, UnicodeError):
            raise ProviderError('BAD_RESPONSE') from None
        with self._lock:
            if self._cancelled or self._terminal is not None:
                return False
            if (self._metadata_bytes + size > MAX_METADATA_BYTES
                    or self._metadata_count >= MAX_METADATA_EVENTS):
                raise ProviderError('BAD_RESPONSE')
            self._metadata_bytes += size
            self._metadata_count += 1
            self._metadata.append(snapshot)
            return True

    def drain(self):
        self.is_set()
        with self._lock:
            if not self._pending and not self._metadata and self._audio is None and (self._terminal is None or self._terminal_delivered):
                return None
            delta = "".join(self._pending)
            self._pending.clear()
            metadata = tuple(self._metadata)
            self._metadata.clear()
            audio = (self._audio,) if self._audio is not None else ()
            if audio:
                self._audio_delivered = True
            self._audio = None
            state, code = self._terminal or ("streaming", None)
            if self._terminal is not None:
                self._terminal_delivered = True
            self._sequence += 1
            return StreamUpdate(self.turn_id, self.generation, self._sequence, delta, state, code, metadata, audio)


def configured_registry(paths):
    """Called only by the I/O worker after an explicit Send command."""
    settings = SettingsService(paths)
    return ProviderRegistry(settings.read(), settings.credential_resolver())


class TextChatService:
    """Worker dispatch holds only Python service state, never a Qt window."""

    def __init__(self, registry_factory, *, evidence_paths=None):
        self.registry_factory = registry_factory
        self.evidence_paths = evidence_paths
        self.mailbox = None
        self.vision_router = None

    async def handle(self, command):
        command_messages(command)
        if command.payload.get('vision') is not None and self.vision_router is None:
            from amika.vision.vision_routing import ConversationVisionRouter
            self.vision_router = ConversationVisionRouter()
        await stream_chat(command, self.mailbox, self.registry_factory, evidence_paths=self.evidence_paths,
                          vision_router=self.vision_router)


async def stream_chat(command, mailbox, registry_factory, *, evidence_paths=None, vision_router=None):
    """Coordinate the optional surface and required main slot in one native turn."""
    registry = iterator = None
    speech = None
    owned_router = None
    tasks = []
    state, code = "failed", "BAD_RESPONSE"
    try:
        messages = command_messages(command)
        if (command.command_id, command.generation) != (mailbox.turn_id, mailbox.generation):
            raise ProviderError("BAD_REQUEST")
        mailbox.bind()
        if mailbox.is_set():
            raise ProviderError("ABORTED")
        vision = command.payload.get('vision')
        if vision is not None:
            if mailbox.vision_exchange is None:
                raise ProviderError('BAD_REQUEST')
            if vision_router is None:
                from amika.vision.vision_routing import ConversationVisionRouter
                owned_router = vision_router = ConversationVisionRouter()
            retained = getattr(vision_router, 'retained_owners', ())
            if retained:
                raise ProviderCleanupError(retained[0])
        registry = registry_factory()
        recalled = None
        if mailbox.memory_runtime is not None and messages and command.operation != 'vision_commentary':
            from amika.memory.errors import MemoryError
            try:
                recalled = await mailbox.memory_runtime.query(
                    messages[-1]['content'] if not command.operation == 'proactive_chat' else '',
                    messages[:-1] if command.operation != 'proactive_chat' else messages, mailbox)
            except MemoryError as error:
                if error.code == 'CLEANUP':
                    mailbox.retained_owners.extend(mailbox.memory_runtime.retained_owners)
                    raise StageError('CLEANUP') from None
        memory = None
        if recalled is not None:
            token, bundle = recalled
            manager = mailbox.memory_runtime.manager
            memory = {'surface': manager.render(bundle, 2000), 'deep': manager.render(bundle, 3600)}
            if not any(memory.values()) or not mailbox.consume_memory(token):
                memory = None
        context = await _chat_visual_context(messages, vision, mailbox, registry, vision_router) if vision is not None else None
        speech = SpeechSession(command, mailbox, registry) if command.payload.get('voice', False) else None
        proactive = command.operation == 'proactive_chat'
        instruction = None
        if proactive:
            from .reflection import proactive_speech_instruction
            instruction = proactive_speech_instruction(command.payload['reason'],
                command.payload['topic'], command.payload['cue'])
        def deep_start():
            selected = command.payload.get('guidance', {})
            if selected.get('hint') or selected.get('plan'):
                if not mailbox.consume_guidance():
                    raise ProviderError('ABORTED')
                mailbox.publish_metadata({'type': 'guidance_consumed'})
        if command.operation == 'vision_commentary':
            iterator = _vision_commentary_events(command, registry, mailbox).__aiter__()
        else:
            iterator = generate_conversation(messages if proactive else messages[:-1],
                None if proactive else messages[-1]['content'], registry=registry,
                cancel_event=mailbox, part_id_prefix=command.command_id + ':', skip_surface=proactive,
                guidance=command.payload.get('guidance'), internal_instruction=instruction,
                on_deep_start=deep_start, strict_cleanup=proactive, vision=context, memory=memory).__aiter__()
        if speech is None:
            await _consume_conversation(iterator, mailbox, None)
        else:
            tasks = [asyncio.create_task(_consume_conversation(iterator, mailbox, speech)),
                asyncio.create_task(speech.run())]
            await asyncio.gather(*tasks)
        if speech is not None:
            mailbox.publish_metadata(speech.finish())
        state, code = "completed", None
    except (StageCleanupError, ProviderCleanupError) as error:
        if not any(owner is error.owner for owner in mailbox.retained_owners):
            mailbox.retained_owners.append(error.owner)
        state, code = 'failed', 'CLEANUP'
    except StageError as error:
        state, code = 'failed', 'BAD_RESPONSE' if error.code == 'EMPTY_REPLY' else error.code
    except ProviderError as error:
        code = error.code
        state = "cancelled" if code == "ABORTED" else "failed"
    except asyncio.CancelledError:
        state, code = "cancelled", "ABORTED"
    except Exception:
        state, code = "failed", "INTERNAL"
    finally:
        cleanup_ok = code != 'CLEANUP' and not mailbox.retained_owners
        for task in tasks:
            if not task.done():
                task.cancel()
        for task in tasks:
            try:
                await task
            except (StageCleanupError, ProviderCleanupError) as error:
                cleanup_ok = False
                if not any(owner is error.owner for owner in mailbox.retained_owners):
                    mailbox.retained_owners.append(error.owner)
            except StageError as error:
                if error.code == 'CLEANUP':
                    cleanup_ok = False
            except (Exception, asyncio.CancelledError):
                pass  # The original task failure above determines the terminal code.
        for owner in (iterator, registry):
            if owner is None:
                continue
            try:
                await owner.aclose()
            except (StageCleanupError, ProviderCleanupError) as error:
                cleanup_ok = False
                if not any(retained is error.owner for retained in mailbox.retained_owners):
                    mailbox.retained_owners.append(error.owner)
            except (Exception, asyncio.CancelledError):
                cleanup_ok = False
                mailbox.retained_owners.append(owner)
        if mailbox.vision_exchange is not None:
            mailbox.vision_exchange.cancel()
        if owned_router is not None:
            owned_router.dispose()
        mailbox.cleanup_confirmed = cleanup_ok
        if not cleanup_ok:
            state, code = "failed", "CLEANUP"
        elif mailbox.is_set():
            state, code = 'cancelled', 'ABORTED'
        if speech is not None and evidence_paths is not None:
            from .speech_evidence import write_playback_receipt
            try:
                def save_receipt():
                    receipt_state = ('cancelled' if mailbox.is_set() and code != 'CLEANUP' else state)
                    write_playback_receipt(evidence_paths, command, receipt_state,
                        speech.finish(), tuple(mailbox.playback_evidence))
                saving = asyncio.create_task(asyncio.to_thread(save_receipt))
                try:
                    await asyncio.shield(saving)
                except asyncio.CancelledError:
                    await saving
                    if code != 'CLEANUP':
                        state, code = 'cancelled', 'ABORTED'
            except Exception:
                mailbox.publish_metadata({'type': 'speech_error', 'code': 'playback_receipt_failed'})
        if mailbox.is_set() and code != 'CLEANUP':
            state, code = 'cancelled', 'ABORTED'
        if (speech is not None and speech.memory_complete and mailbox.memory_runtime is not None
                and mailbox.memory_speech_context is not None and cleanup_ok and not mailbox.is_set()):
            from amika.memory.errors import MemoryError
            record = {'context': mailbox.memory_speech_context, 'turnId': command.command_id,
                'speechId': command.command_id + ':speech', 'origin': mailbox.memory_speech_context.origin,
                'generationState': state, 'cleanupConfirmed': True,
                'summary': speech.finish(), 'sentences': tuple(speech.memory_sentences)}
            try:
                await mailbox.memory_runtime.archive_playback(record, mailbox)
            except MemoryError as error:
                if error.code == 'CLEANUP':
                    mailbox.retained_owners.extend(mailbox.memory_runtime.retained_owners)
                    mailbox.cleanup_confirmed = False
                    state, code = 'failed', 'CLEANUP'
            except asyncio.CancelledError:
                state, code = 'cancelled', 'ABORTED'
            except Exception:
                pass  # Optional archival cannot break already acknowledged speech.
        if mailbox.is_set() and code != 'CLEANUP':
            state, code = 'cancelled', 'ABORTED'
        mailbox.finish(state, code)


async def _vision_commentary_events(command, registry, mailbox):
    """Reuse native sentence/tag preparation; the text never enters an LLM."""
    from .reply_stream import ReplyStream
    options = registry.reply_options() if hasattr(registry, 'reply_options') else {
        'tts_available': registry.get('tts') is not None, 'tts_params': {}}
    if options.get('tts_available') is not True:
        raise ProviderError('UNSUPPORTED')
    segment = {'register': 'casual', 'emotion': command.payload['emotion']}
    if command.payload.get('speechEmotion') is not None:
        segment['speechEmotion'] = command.payload['speechEmotion']
    segment['text'] = command.payload['text']
    stream = ReplyStream(tts_available=True, tts_params=options.get('tts_params'))
    events = (*stream.push(json.dumps({'segments': [segment]}, ensure_ascii=False)), *stream.finish())
    part_id = command.command_id + ':vision'
    display, started, sentence_index = '', False, 0
    for event in events:
        if mailbox.is_set():
            raise ProviderError('ABORTED')
        event = dict(event)
        if event['type'] == 'delta':
            if not started:
                started = True
                yield freeze({'type': 'reply_part', 'stage': 'vision', 'partId': part_id,
                    'status': 'start', 'text': ''})
            display += event['text']
            yield freeze({'type': 'reply_part', 'stage': 'vision', 'partId': part_id,
                'status': 'delta', 'text': event['text']})
        event.update(stage='vision', partId=part_id)
        if event['type'] == 'sentence':
            event['segmentId'] = f'{part_id}:{sentence_index}'
            event.setdefault('register', 'casual')
            event.setdefault('emotion', command.payload['emotion'])
            sentence_index += 1
        elif 'segmentId' in event:
            event['segmentId'] = f"{part_id}:{event['segmentId']}"
        yield freeze(event)
    if started:
        yield freeze({'type': 'reply_part', 'stage': 'vision', 'partId': part_id,
            'status': 'done', 'text': display})
    yield freeze({'type': 'conversation_done', 'text': display.strip(),
        'emotion': command.payload['emotion'], 'origin': 'vision'})


async def _chat_visual_context(messages, vision, mailbox, registry, router):
    """Route a frozen turn snapshot; fresh inspections never use passive cache."""
    selections, background = vision['selections'], vision['context']
    observations = (tuple(item for item in background['sources'] if mailbox.background_context_current(item['source']))
                    if background is not None else ())
    decision = await router.route(messages[-1]['content'], registry=registry, history=messages[:-1],
        availability={source: selected['active'] for source, selected in selections.items()},
        observations=observations, capture_sessions=selections, cancel_event=mailbox,
        revision_current=lambda: not mailbox.is_set())
    if mailbox.is_set():
        raise ProviderError('ABORTED')
    if decision.sources:
        if not mailbox.publish_vision_dependencies(decision.sources):
            raise ProviderError('ABORTED')
        try:
            context = await mailbox.vision_exchange.inspect(decision, cancel_event=mailbox)
        except ProviderError as error:
            if error.code in ('ABORTED', 'CLEANUP'):
                raise
            context = {'requested': True,
                'sources': [{'source': source, 'status': 'failed'} for source in decision.sources]}
        context = mailbox.publish_visual_context(context)
        router.remember(tuple(item['source'] for item in context['sources'] if item['status'] == 'fresh'), selections)
        return context
    if not mailbox.background_context_current():
        background = None
    return mailbox.publish_visual_context(background, background=background is not None)


async def _consume_conversation(iterator, mailbox, speech):
    done = False
    async for event in iterator:
        if mailbox.is_set():
            raise ProviderError('ABORTED')
        if done:
            raise ProviderError('BAD_RESPONSE')
        admitted = mailbox.publish(event['text']) if event['type'] == 'delta' else mailbox.publish_metadata(event)
        if not admitted:
            raise ProviderError('ABORTED')
        if event['type'] == 'conversation_done':
            done = True
        elif event['type'] == 'sentence' and speech is not None:
            speech.enqueue(event)
    if not done:
        raise ProviderError('BAD_RESPONSE')
    if speech is not None:
        speech.end_generation()
