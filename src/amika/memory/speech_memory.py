"""Archive exact live acknowledged PCM speech, never diagnostic receipts."""

from collections.abc import Mapping
from dataclasses import dataclass
import hashlib
import math

from amika.audio.clock import PlaybackIdentity, pause_frames
from amika.conversation.reply_text import sanitize_speech_text
from amika.conversation.speech import SpeechPacket
from .errors import MemoryError


ORIGINS = frozenset(('conversation', 'proactive', 'vision'))


@dataclass(frozen=True)
class SpeechMemoryContext:
    session_id: str
    turn_id: str
    origin: str
    generation: object
    user_text: str


def capture_speech_context(manager, session_id, turn_id, user_text='', origin='conversation'):
    token = manager.capture_context()
    if (token is None or origin not in ORIGINS or type(session_id) is not str or not session_id
            or type(turn_id) is not str or not turn_id or type(user_text) is not str):
        return None
    if any('\0' in item or len(item.encode('utf-16-le')) // 2 > 65536
           for item in (session_id, turn_id, user_text)):
        return None
    return SpeechMemoryContext(session_id, turn_id, origin, token,
                               user_text.strip() if origin == 'conversation' else '')


def clean_spoken_text(text):
    if type(text) is not str or '\0' in text:
        return ''
    try:
        text.encode('utf-8')
        return sanitize_speech_text(text)[0].strip()
    except (UnicodeError, TypeError, ValueError):
        return ''


def validate_packet_evidence(packet, evidence, playback_identity=None):
    """Native admission already proves stopped-worker ownership; verify its shape."""
    if type(packet) is not SpeechPacket or not isinstance(evidence, Mapping):
        return False
    if packet.feed is not None and (not packet.feed.sealed or packet.feed.cancelled):
        return False
    identifiers = {'turnId': packet.turn_id, 'speechId': packet.speech_id,
        'segmentId': packet.segment_id, 'requestId': packet.request_id,
        'partId': packet.cue['partId'], 'stage': packet.cue['stage']}
    if any(evidence.get(key) != value for key, value in identifiers.items()):
        return False
    if (any(type(evidence.get(key)) is not int for key in ('generation', 'mute_revision',
            'sample_rate', 'voice_frames', 'before_frames', 'after_frames', 'processed_frames'))
            or evidence['generation'] <= 0 or evidence['mute_revision'] < 0
            or evidence.get('generation_ended') is not True or evidence.get('drained') is not True
            or evidence.get('owned') is not False):
        return False
    expected = (packet.sample_rate, packet.voice_frames,
        pause_frames(packet.pause_before_ms, packet.sample_rate),
        pause_frames(packet.pause_after_ms, packet.sample_rate))
    if tuple(evidence[key] for key in ('sample_rate', 'voice_frames', 'before_frames', 'after_frames')) != expected:
        return False
    if evidence['processed_frames'] != sum(expected[1:]):
        return False
    if playback_identity is not None:
        if (type(playback_identity) is not PlaybackIdentity
                or (playback_identity.turn_id, playback_identity.speech_id, playback_identity.segment_id,
                    playback_identity.generation, playback_identity.mute_revision)
                != (packet.turn_id, packet.speech_id, packet.segment_id,
                    evidence['generation'], evidence['mute_revision'])):
            return False
    return True


def validate_playback_record(record, manager):
    if not isinstance(record, Mapping):
        return None
    context, summary, sentences = record.get('context'), record.get('summary'), record.get('sentences')
    if (type(context) is not SpeechMemoryContext or not manager.generation_current(context.generation)
            or record.get('origin') != context.origin or record.get('turnId') != context.turn_id
            or record.get('cleanupConfirmed') is not True
            or record.get('generationState') not in ('completed', 'failed')
            or not isinstance(summary, Mapping) or summary.get('played') is not True
            or summary.get('reason') != 'played' or not isinstance(sentences, (list, tuple))
            or not 1 <= len(sentences) <= 128 or summary.get('playedSegments') != len(sentences)):
        return None
    speech_id = record.get('speechId')
    if type(speech_id) is not str or not speech_id or '\0' in speech_id or len(speech_id) > 256:
        return None
    texts, requests = [], set()
    command_generation = mute_revision = None
    last_playback_generation = 0
    for sentence in sentences:
        if not isinstance(sentence, Mapping):
            return None
        packet, evidence = sentence.get('packet'), sentence.get('evidence')
        if (type(sentence.get('playbackIdentity')) is not PlaybackIdentity
                or not validate_packet_evidence(packet, evidence, sentence['playbackIdentity'])):
            return None
        if (packet.turn_id != context.turn_id or packet.speech_id != speech_id
                or packet.request_id in requests
                or evidence['generation'] <= last_playback_generation):
            return None
        if command_generation is None:
            command_generation, mute_revision = packet.generation, evidence['mute_revision']
        elif packet.generation != command_generation or evidence['mute_revision'] != mute_revision:
            return None
        text = clean_spoken_text(sentence.get('text'))
        if not text:
            return None
        texts.append(text)
        requests.add(packet.request_id)
        last_playback_generation = evidence['generation']
    assistant_text = ' '.join(texts).strip()
    if len(assistant_text.encode('utf-16-le')) // 2 > 65536:
        return None
    timestamp = manager.now()
    if type(timestamp) not in (int, float) or not math.isfinite(timestamp):
        return None
    event_id = 'speech_' + hashlib.sha256((context.session_id + '\0' + speech_id).encode('utf-8')).hexdigest()[:48]
    return {'id': event_id, 'sessionId': context.session_id, 'turnId': context.turn_id,
        'speechId': speech_id, 'origin': context.origin, 'timestamp': timestamp,
        'userText': context.user_text if context.origin == 'conversation' else '',
        'assistantText': assistant_text}


async def archive_playback_record(manager, record, *, cancel_event=None):
    event = validate_playback_record(record, manager)
    if event is None:
        return False
    try:
        await manager.archive(event, context=record['context'].generation, cancel_event=cancel_event)
        return True
    except MemoryError as error:
        if error.code == 'CLEANUP':
            raise
        return False  # Optional archival failure must not break acknowledged audio release.
