"""Playback receipts contain bounded device facts, never conversation or secrets."""

import json

import pytest

from amika.conversation.speech_evidence import write_playback_receipt
from amika.conversation.text_chat import chat_command
from amika.core.files import StorageError
from amika.core.paths import AppPaths


def selected():
    return chat_command('turn', 1, [{'role': 'user', 'content': 'private dialogue'}], voice=True)


def summary():
    return {'type': 'speech_done', 'played': True, 'playedSegments': 1, 'reason': 'played'}


def acknowledgment(index=1):
    return {'turnId': 'turn', 'speechId': 'turn:speech', 'segmentId': 'segment', 'requestId': index,
        'partId': 'part', 'stage': 'deep', 'generation': index, 'mute_revision': 0,
        'sample_rate': 24000, 'voice_frames': 2400, 'before_frames': 0, 'after_frames': 4800,
        'processed_frames': 7200, 'generation_ended': True, 'drained': True, 'owned': False}


def test_latest_receipt_keeps_consumed_clock_facts_separate_from_memory(tmp_path):
    paths = AppPaths(tmp_path)
    write_playback_receipt(paths, selected(), 'completed', summary(), [acknowledgment()])
    data = paths.child('speech-playback.json').read_text()
    value = json.loads(data)
    assert value['acknowledgments'][0]['processed_frames'] == 7200
    assert value['played'] and value['memoryExtracted'] is False
    assert 'private dialogue' not in data and not paths.child('settings.json').exists()
    assert not paths.child('memory').exists()


def test_receipt_size_is_bounded_and_older_state_is_not_imported(tmp_path):
    paths = AppPaths(tmp_path)
    paths.child('speech-playback.json').write_text('untrusted previous data')
    write_playback_receipt(paths, selected(), 'completed', summary(), [acknowledgment(i) for i in range(1, 2049)])
    value = json.loads(paths.child('speech-playback.json').read_text())
    assert len(value['acknowledgments']) == value['retainedAcknowledgments'] == 128
    assert value['acknowledgments'][0]['requestId'] == 1921


@pytest.mark.parametrize('field', ['pcm', 'text', 'apiKey', 'providerUrl'])
def test_receipt_rejects_unsupported_sensitive_fields(tmp_path, field):
    with pytest.raises(ValueError):
        write_playback_receipt(AppPaths(tmp_path), selected(), 'completed', summary(),
            [{**acknowledgment(), field: 'private'}])
    assert not tmp_path.joinpath('speech-playback.json').exists()


def test_busy_receipt_writer_preserves_existing_receipt(tmp_path):
    paths = AppPaths(tmp_path)
    paths.child('speech-playback.json').write_text('previous fixture')
    paths.child('speech-playback.json.lock').write_text('other owner')
    with pytest.raises(StorageError):
        write_playback_receipt(paths, selected(), 'completed', summary(), [acknowledgment()])
    assert paths.child('speech-playback.json').read_text() == 'previous fixture'


def test_visual_speech_receipt_has_no_user_or_reflection_provenance(tmp_path):
    from amika.conversation.text_chat import vision_commentary_command
    paths = AppPaths(tmp_path)
    command = vision_commentary_command('turn', 1, 'Approved private visual commentary.')
    write_playback_receipt(paths, command, 'completed', summary(), [acknowledgment()])
    raw = paths.child('speech-playback.json').read_text()
    document = json.loads(raw)
    assert document['origin'] == 'vision' and not document['memoryExtracted']
    assert document['acknowledgments'][0]['processed_frames'] == 7200
    assert 'Approved private visual commentary.' not in raw
    assert not any(field in document for field in ('user', 'messages', 'reflectionRequest', 'vision'))
