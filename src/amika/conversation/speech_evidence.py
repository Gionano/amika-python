"""A bounded latest playback receipt, separate from settings and memory."""

import json

from amika.core.files import atomic_write, writer_lock


def write_playback_receipt(paths, command, state, summary, acknowledgments):
    """Worker-only write; never inspect an older receipt or infer memory facts."""
    summary_fields = {'type', 'played', 'playedSegments', 'reason'}
    acknowledgment_fields = {'turnId', 'speechId', 'segmentId', 'requestId', 'partId', 'stage',
        'generation', 'mute_revision', 'sample_rate', 'voice_frames', 'before_frames', 'after_frames',
        'processed_frames', 'generation_ended', 'drained', 'owned'}
    if (set(summary) != summary_fields or state not in {'completed', 'cancelled', 'failed'}
            or any(set(value) != acknowledgment_fields for value in acknowledgments)):
        raise ValueError('Playback receipt contains unsupported fields')
    document = {'version': 1, 'turnId': command.command_id, 'generation': command.generation,
        'origin': ('vision' if command.operation == 'vision_commentary' else
            'proactive' if command.operation == 'proactive_chat' else 'conversation'),
        'generationState': state, **dict(summary), 'acknowledgments': [dict(value) for value in acknowledgments[-128:]],
        'retainedAcknowledgments': min(128, len(acknowledgments)), 'memoryExtracted': False}
    data = json.dumps(document, ensure_ascii=True, allow_nan=False).encode('ascii')
    if len(data) > 256 * 1024:
        raise ValueError('Playback receipt exceeds its limit')
    path = paths.child('speech-playback.json')
    with writer_lock(path):
        atomic_write(path, data)
