"""Deterministic native reflection/readiness policy; no clocks, timers or I/O."""

from collections import OrderedDict
from collections.abc import Mapping
from dataclasses import dataclass, field
import math
import re

from amika.core.messages import freeze
from .reply_parser import utf16_clip


MAX_UNANSWERED = 2
REQUIRED_SLOTS = ('reflection', 'llm', 'tts')
MAX_COMPLETED = 16
MAX_TOPICS = 8


def _time(value):
    if type(value) not in (int, float) or not 0 <= value <= 1e12 or not math.isfinite(value):
        raise ValueError('A finite monotonic timestamp is required.')
    return float(value)


def _identity(value):
    if type(value) is not str or not value or len(value) > 256 or '\0' in value:
        raise ValueError('A bounded native identity is required.')
    try:
        if len(value.encode('utf-8')) > 1024:
            raise ValueError('A bounded native identity is required.')
    except UnicodeError:
        raise ValueError('A bounded native identity is required.') from None
    return value


def _text(value, maximum):
    if type(value) is not str:
        return ''
    try:
        value.encode('utf-8')
    except UnicodeError:
        return ''
    return utf16_clip(value.strip().replace('\0', ''), maximum)


def _reason(value):
    return value if type(value) is str and re.fullmatch(r'[A-Za-z0-9_.:-]{1,64}', value) else 'provider_error'


@dataclass(frozen=True)
class Attempt:
    session_id: str
    attempt_id: int
    sequence: int
    reason: str
    request: str = field(repr=False)
    quiet_seconds: float


@dataclass
class _PendingReflection:
    request: str = field(repr=False)
    turn_id: str
    speech_id: str
    sequence: int
    playback_done: bool


@dataclass(frozen=True)
class _CompletedSpeech:
    turn_id: str
    sequence: int
    played: bool
    has_audio: bool


@dataclass
class _Session:
    last_activity: float
    audio_ready: bool = False
    user_active: bool = False
    busy: bool = False
    available: dict = field(default_factory=lambda: dict.fromkeys(REQUIRED_SLOTS, False))
    attempted: bool = False
    unanswered: int = 0
    sequence: int = 0
    topics: list = field(default_factory=list, repr=False)
    current_topic: str | None = field(default=None, repr=False)
    completed: OrderedDict = field(default_factory=OrderedDict, repr=False)
    vision_completed: OrderedDict = field(default_factory=OrderedDict, repr=False)
    reflection_requests: OrderedDict = field(default_factory=OrderedDict, repr=False)
    pending: _PendingReflection | None = field(default=None, repr=False)
    hint: str = field(default='', repr=False)
    plan: tuple = field(default=(), repr=False)
    last_reflection_action: str | None = None
    outcome: tuple | None = None


@dataclass
class _ActiveAttempt:
    token: Attempt
    was_attempted: bool
    stage: str = 'decision'
    turn_id: str | None = None
    speech_id: str | None = None
    finished: bool = False
    playback_done: bool = False


class ProactiveConversation:
    """Explicit readiness plus immutable attempt ownership drive all transitions.

    The GUI supplies current busy/provider snapshots and monotonic timestamps.
    The policy never acknowledges an audio device itself. Only the owning native
    playback controller may report played/has_audio after verified cleanup.
    """

    def __init__(self, *, enabled=False, delay_seconds=30, max_sessions=32):
        self.client_enabled = {}
        if type(max_sessions) is not int or not 1 <= max_sessions <= 128:
            raise ValueError('A bounded native session capacity is required.')
        self.enabled = enabled is True
        self.delay_seconds = self._delay(delay_seconds)
        self.max_sessions = max_sessions
        self.sessions = {}
        self.latest_session = None
        self._sequence = self._attempt_id = 0
        self._active = None

    @staticmethod
    def _delay(value):
        try:
            number = float(value) if type(value) in (str, int, float) else math.nan
        except (ValueError, OverflowError):
            number = math.nan
        return min(3600.0, max(10.0, number)) if math.isfinite(number) else 30.0

    @property
    def active_attempt(self):
        return self._active.token if self._active is not None else None

    def _select_latest(self):
        ready = [(name, state) for name, state in self.sessions.items() if state.audio_ready]
        self.latest_session = max(ready, key=lambda pair: pair[1].sequence)[0] if ready else None

    def register(self, session_id, now, *, audio_ready=False):
        _identity(session_id)
        now = _time(now)
        if session_id not in self.sessions and len(self.sessions) >= self.max_sessions:
            raise ValueError('The native conversation session capacity is full.')
        self.unregister(session_id)
        self.sessions[session_id] = _Session(now)
        self.set_ready(session_id, audio_ready, now)

    def unregister(self, session_id):
        self.cancel(session_id, 'disconnected')
        removed = self.sessions.pop(session_id, None) is not None
        if self.latest_session == session_id:
            self._select_latest()
        return removed

    def set_ready(self, session_id, ready, now):
        state = self.sessions.get(session_id)
        if state is None or type(ready) is not bool:
            return False
        now = _time(now)
        was_ready, state.audio_ready = state.audio_ready, ready
        if not ready:
            self.cancel(session_id, 'audio_unavailable', include_vision=False)
            active_visual = (self._active is not None and self._active.token.reason == 'vision'
                and self._active.token.session_id == session_id)
            if self.latest_session == session_id and not active_visual:
                self._select_latest()
        elif not was_ready:
            self.cancel(None, 'conversation_changed')
            state.last_activity = now
            state.attempted, state.outcome = False, None
            self._sequence += 1
            state.sequence = self._sequence
            self.latest_session = session_id
        return True

    def set_enabled(self, enabled, now, *, delay_seconds=None):
        now = _time(now)
        was_enabled, self.enabled = self.enabled, enabled is True
        if delay_seconds is not None:
            self.delay_seconds = self._delay(delay_seconds)
        if not self.enabled:
            self.cancel(None, 'disabled', include_vision=False)
        elif not was_enabled:
            for state in self.sessions.values():
                state.last_activity = now
                state.attempted, state.outcome = False, None
        return freeze({'enabled': self.enabled, 'delaySeconds': self.delay_seconds})

    def user_activity(self, session_id, now, *, active=False):
        state = self.sessions.get(session_id)
        if state is None:
            return False
        now = _time(now)
        self.cancel(None, 'user_activity')
        state.last_activity, state.user_active = now, active is True
        self._sequence += 1
        state.sequence = self._sequence
        state.attempted, state.outcome, state.unanswered = False, None, 0
        self.latest_session = session_id
        return True

    def update_session(self, session_id, *, busy=False, available=None):
        state = self.sessions.get(session_id)
        if state is None or type(busy) is not bool:
            return False
        if available is not None:
            if not isinstance(available, Mapping) or set(available) != set(REQUIRED_SLOTS):
                return False
            if any(type(value) is not bool for value in available.values()):
                return False
            state.available = dict(available)
        state.busy = busy
        return True

    def guidance(self, session_id, *, consume=False):
        state = self.sessions.get(session_id)
        result = freeze({'hint': state.hint if state is not None else '',
            'plan': state.plan if state is not None else ()})
        if state is not None and consume:
            state.hint = ''
        return result

    def topics(self, session_id):
        state = self.sessions.get(session_id)
        return tuple(state.topics) if state is not None else ()

    def clear_guidance(self, session_id, *, fields=('hint', 'plan')):
        """Retract only the retired visual fields selected by their GUI leases."""
        if (type(fields) is not tuple or len(fields) > 2
                or any(type(name) is not str or name not in ('hint', 'plan') for name in fields)
                or len(set(fields)) != len(fields)):
            raise ValueError('Select distinct hint/plan guidance fields.')
        state = self.sessions.get(session_id)
        if state is None:
            return False
        if 'hint' in fields:
            state.hint = ''
        if 'plan' in fields:
            state.plan = ()
        return True

    def can_start_vision(self, session_id, now, tts_available, voice_ready=True):
        """Visual speech has independent explicit readiness, never an AI decision."""
        _time(now)
        state = self.sessions.get(session_id)
        return (tts_available is True and voice_ready is True and state is not None
            and self.latest_session == session_id and self._active is None
            and not self._any_busy() and state.unanswered < MAX_UNANSWERED)

    def start_vision(self, session_id, now, turn_id, speech_id, *, tts_available, voice_ready=True):
        """Reserve one source-supervised visual speech attempt without reflection."""
        now = _time(now)
        if not self.can_start_vision(session_id, now, tts_available, voice_ready):
            return None
        try:
            _identity(turn_id)
            _identity(speech_id)
        except ValueError:
            return None
        state = self.sessions[session_id]
        if speech_id in state.completed or speech_id in state.vision_completed:
            return None
        self._attempt_id += 1
        token = Attempt(session_id, self._attempt_id, state.sequence, 'vision', '',
            max(0.0, now - state.last_activity))
        self._active = _ActiveAttempt(token, state.attempted, stage='speaking',
            turn_id=turn_id, speech_id=speech_id)
        return token

    def request_reflection(self, session_id, request, turn_id, speech_id):
        state = self.sessions.get(session_id)
        text = _text(request, 1200)
        if (state is None or not self.enabled or not state.audio_ready or state.user_active
                or self.latest_session != session_id or state.unanswered >= MAX_UNANSWERED or not text):
            return False
        try:
            _identity(turn_id)
            _identity(speech_id)
        except ValueError:
            return False
        if speech_id in state.reflection_requests:
            return False
        active = self._active
        if (speech_id in state.vision_completed or active is not None and active.token.reason == 'vision'
                and (active.turn_id, active.speech_id) == (turn_id, speech_id)):
            return False
        completed = state.completed.get(speech_id)
        if completed is not None and (not completed.played or not completed.has_audio
                or completed.sequence != state.sequence or completed.turn_id != turn_id):
            return False
        state.reflection_requests[speech_id] = None
        if len(state.reflection_requests) > MAX_COMPLETED:
            state.reflection_requests.popitem(last=False)
        state.pending = _PendingReflection(text, turn_id, speech_id, state.sequence, completed is not None)
        return True

    def playback_completed(self, session_id, now, turn_id, speech_id, *, origin='conversation',
                           played=False, has_audio=False, reason=None, sequence=None):
        state = self.sessions.get(session_id)
        if state is None or type(played) is not bool or type(has_audio) is not bool:
            return False
        now = _time(now)
        try:
            _identity(turn_id)
            _identity(speech_id)
        except ValueError:
            return False
        if sequence is not None and (type(sequence) is not int or sequence != state.sequence):
            return False
        if origin not in ('conversation', 'proactive', 'vision'):
            return False
        if origin == 'vision':
            active = self._active
            if (speech_id in state.vision_completed or active is None or active.token.reason != 'vision'
                    or active.token.session_id != session_id or not self.current(active.token)
                    or active.stage != 'speaking' or (active.turn_id, active.speech_id) != (turn_id, speech_id)):
                return False
            state.vision_completed[speech_id] = _CompletedSpeech(turn_id, state.sequence, played, has_audio)
            if len(state.vision_completed) > MAX_COMPLETED:
                state.vision_completed.popitem(last=False)
            state.last_activity = now
            if played and has_audio:
                state.unanswered += 1
            if state.unanswered >= MAX_UNANSWERED:
                state.pending = None
            active.playback_done = True
            if active.finished:
                self._active = None
            return True
        if speech_id in state.completed:
            return False
        active = self._active if self._active is not None and self._active.token.session_id == session_id else None
        if origin == 'proactive' and (active is None or not self.current(active.token)
                or active.stage != 'speaking' or (active.turn_id, active.speech_id) != (turn_id, speech_id)):
            return False
        state.completed[speech_id] = _CompletedSpeech(turn_id, state.sequence, played, has_audio)
        if len(state.completed) > MAX_COMPLETED:
            state.completed.popitem(last=False)
        state.last_activity = now
        pending = state.pending
        if pending is not None and pending.speech_id == speech_id:
            if played and has_audio and pending.sequence == state.sequence and pending.turn_id == turn_id:
                pending.playback_done = True
            else:
                state.pending = None
        if origin == 'proactive':
            state.attempted = not (played and has_audio)
            if state.attempted:
                state.outcome = ('failed', 'no_audio' if not has_audio else
                    'playback_timeout' if reason in ('timeout', 'playback_timeout') else 'awaiting_activity')
            else:
                state.outcome = None
                state.unanswered += 1
                if state.current_topic:
                    state.topics = [*state.topics, state.current_topic][-MAX_TOPICS:]
            state.current_topic = None
            active.playback_done = True
            if active.finished:
                self._active = None
        else:
            state.attempted, state.outcome = False, None
        if state.unanswered >= MAX_UNANSWERED:
            state.pending = None
        return True

    def cancel(self, session_id=None, reason='cancelled', *, include_vision=True):
        _reason(reason)
        changed = False
        for name, state in self.sessions.items():
            if session_id is None or name == session_id:
                changed = changed or state.pending is not None
                state.pending = None
        active = self._active
        if active is None or session_id is not None and active.token.session_id != session_id:
            return changed
        if not include_vision and active.token.reason == 'vision':
            return changed
        self._active = None
        state = self.sessions.get(active.token.session_id)
        if state is not None:
            state.current_topic, state.attempted = None, True
        return True

    def current(self, attempt):
        if type(attempt) is not Attempt or self._active is None or self._active.token is not attempt:
            return False
        state = self.sessions.get(attempt.session_id)
        if attempt.reason == 'vision':
            return (state is not None and self.latest_session == attempt.session_id
                and state.sequence == attempt.sequence and not state.user_active)
        return (state is not None and self.enabled and state.audio_ready
            and self.latest_session == attempt.session_id and state.sequence == attempt.sequence)

    def _any_busy(self):
        return any(state.user_active or state.busy for state in self.sessions.values())

    @staticmethod
    def _available(state):
        return all(state.available.values())

    def begin(self, now):
        now = _time(now)
        state = self.sessions.get(self.latest_session)
        if (not self.enabled or self._active is not None or state is None or not state.audio_ready
                or state.user_active or state.unanswered >= MAX_UNANSWERED):
            return None
        pending = state.pending
        if pending is not None and (not pending.playback_done or pending.sequence != state.sequence):
            return None
        quiet = max(0.0, now - state.last_activity)
        if pending is None and (state.attempted or quiet < self.delay_seconds):
            return None
        if self._any_busy() or not self._available(state):
            return None
        self._attempt_id += 1
        token = Attempt(self.latest_session, self._attempt_id, state.sequence,
            'reflection' if pending is not None else 'idle', pending.request if pending is not None else '', quiet)
        self._active = _ActiveAttempt(token, state.attempted)
        state.pending, state.attempted = None, True
        return token

    def apply_decision(self, attempt, decision, now, *, recent_speech=()):
        from .reflection import repeats_topic
        now = _time(now)
        if not self.current(attempt):
            return 'CANCELLED'
        state, active = self.sessions[attempt.session_id], self._active
        if active.stage != 'decision':
            return 'CANCELLED'
        if (self._any_busy() or not self._available(state)
                or attempt.reason == 'idle' and now - state.last_activity < self.delay_seconds):
            state.attempted = False if attempt.reason == 'idle' else active.was_attempted
            self._active = None
            return 'WAIT'
        if not isinstance(decision, Mapping):
            self.fail(attempt, 'invalid_decision')
            return 'SKIP'
        action = decision.get('action')
        action = action.upper() if type(action) is str else 'SKIP'
        hint = _text(decision.get('hint'), 800)
        plan = decision.get('plan')
        plan = tuple(item for value in plan[:8] if (item := _text(value, 200))) if isinstance(plan, (list, tuple)) else None
        topic = _text(decision.get('topic'), 200)
        cue = _text(decision.get('cue'), 1200) or topic
        topic = topic or _text(cue, 200)
        state.last_reflection_action = action if action in ('GUIDE', 'SPEAK') else 'SKIP'
        if action in ('GUIDE', 'SPEAK'):
            if hint:
                state.hint = hint
            if plan is not None:
                state.plan = plan
        if action == 'GUIDE' and (hint or plan is not None):
            state.attempted = attempt.reason == 'idle' or active.was_attempted
            state.outcome = ('guided', 'private_guidance')
            self._active = None
            return 'GUIDE'
        if action != 'SPEAK' or not cue:
            state.attempted = attempt.reason == 'idle' or active.was_attempted
            state.outcome = ('skipped', 'no_topic')
            self._active = None
            return 'SKIP'
        if repeats_topic(topic, [*state.topics, *tuple(recent_speech)[-4:]]):
            state.attempted = attempt.reason == 'idle' or active.was_attempted
            state.outcome = ('skipped', 'duplicate_topic')
            self._active = None
            return 'SKIP'
        active.stage = 'speaking'
        state.current_topic, state.outcome = topic, None
        return 'SPEAK'

    def attach_speech(self, attempt, turn_id, speech_id):
        if not self.current(attempt) or self._active.stage != 'speaking':
            return False
        try:
            _identity(turn_id)
            _identity(speech_id)
        except ValueError:
            return False
        active = self._active
        if active.speech_id is not None:
            return (active.turn_id, active.speech_id) == (turn_id, speech_id)
        active.turn_id, active.speech_id = turn_id, speech_id
        return True

    def finish_generation(self, attempt, *, ok=True):
        if not self.current(attempt):
            return False
        active = self._active
        if active.stage != 'speaking':
            return False
        if ok is not True or active.speech_id is None:
            self.fail(attempt, 'speech_failed' if ok is not True else 'no_audio')
            return False
        active.finished = True
        if active.playback_done:
            self._active = None
        return True

    def fail(self, attempt, reason):
        if not self.current(attempt):
            return False
        active, state = self._active, self.sessions[attempt.session_id]
        state.attempted = active.stage == 'speaking' or attempt.reason == 'idle' or active.was_attempted
        state.outcome = ('failed', _reason(reason))
        state.current_topic = None
        self._active = None
        return True

    def status(self, session_id, now):
        state = self.sessions.get(session_id)
        if state is None:
            return None
        quiet = max(0.0, _time(now) - state.last_activity)
        active = self._active if self._active is not None and self._active.token.session_id == session_id else None
        status, reason = 'waiting', 'quiet_delay'
        if not self.enabled:
            status, reason = 'disabled', 'disabled'
        elif not state.audio_ready:
            status, reason = 'unarmed', 'audio_not_ready'
        elif self.latest_session != session_id:
            status, reason = 'paused', 'another_conversation'
        elif state.user_active:
            status, reason = 'blocked', 'user_input'
        elif active is not None:
            status, reason = ('deciding' if active.stage == 'decision' else 'speaking' if active.finished else 'generating'), None
        elif state.unanswered >= MAX_UNANSWERED:
            status, reason = 'paused', 'unanswered_limit'
        elif state.attempted and not (state.pending is not None and state.pending.playback_done):
            status, reason = state.outcome or ('paused', 'awaiting_activity')
        elif not self._available(state):
            status, reason = 'blocked', 'unavailable_' + next(slot for slot in REQUIRED_SLOTS if not state.available[slot])
        elif self._any_busy():
            status, reason = 'blocked', 'conversation_busy'
        elif state.pending is not None:
            status, reason = 'waiting', 'reflection_playback'
        return freeze({'type': 'proactive_status', 'status': status, 'reason': reason,
            'enabled': self.enabled, 'quietForMs': quiet * 1000,
            'remainingMs': max(0.0, self.delay_seconds - quiet) * 1000,
            'delaySeconds': self.delay_seconds, 'unanswered': state.unanswered,
            'decisionTimeoutMs': 30000, 'audioReady': state.audio_ready,
            'reflectionPending': state.pending is not None, 'hasHint': bool(state.hint),
            'hasPlan': bool(state.plan), 'lastReflectionAction': state.last_reflection_action,
            'trigger': active.token.reason if active is not None else None})
