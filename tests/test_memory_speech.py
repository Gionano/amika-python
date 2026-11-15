"""Live exact packet/clock evidence admits combined spoken originals only."""

import asyncio
from copy import deepcopy
from dataclasses import replace

import pytest

from amika.audio.clock import PlaybackIdentity, pause_frames
from amika.memory.speech_memory import (
    archive_playback_record, capture_speech_context, validate_playback_record,
)
from test_memory_manager import make
from test_speech_playback import packet


def played_sentence(request=1, text='[happy] Spoken surface.', *, part='surface', generation=None):
    value = packet(request=request)
    value = replace(value, cue={**value.cue, 'stage': part, 'partId': part})
    identity = PlaybackIdentity(value.turn_id, value.speech_id, value.segment_id, 0, request if generation is None else generation)
    before, after = pause_frames(value.pause_before_ms, value.sample_rate), pause_frames(value.pause_after_ms, value.sample_rate)
    frames = len(value.pcm) // 2
    evidence = {'turnId': value.turn_id, 'speechId': value.speech_id, 'segmentId': value.segment_id,
        'requestId': value.request_id, 'partId': value.cue['partId'], 'stage': value.cue['stage'],
        'generation': identity.generation, 'mute_revision': identity.mute_revision, 'sample_rate': value.sample_rate,
        'voice_frames': frames, 'before_frames': before, 'after_frames': after,
        'processed_frames': frames + before + after, 'generation_ended': True, 'drained': True, 'owned': False}
    return {'text': text, 'packet': value, 'evidence': evidence, 'playbackIdentity': identity}


def record(manager, *, origin='conversation', state='completed', sentences=None):
    return {'context': capture_speech_context(manager, 'session', 'turn', 'I prefer Hikari.', origin),
        'turnId': 'turn', 'speechId': 'turn:speech', 'origin': origin, 'generationState': state,
        'cleanupConfirmed': True, 'summary': {'type': 'speech_done', 'played': True,
            'playedSegments': len(sentences) if sentences is not None else 1, 'reason': 'played'},
        'sentences': sentences if sentences is not None else [played_sentence()]}


def test_combined_spoken_surface_deep_original_and_surviving_surface_after_deep_failure(tmp_path):
    async def check():
        manager, store, _, _ = await make(tmp_path)
        supplied = record(manager, sentences=[played_sentence(), played_sentence(2, 'Spoken deep.', part='deep')])
        assert await archive_playback_record(manager, supplied)
        original = store.event(store.refresh()['eventIds'][0])
        assert original['assistantText'] == 'Spoken surface. Spoken deep.' and original['userText'] == 'I prefer Hikari.'
        # Separate successfully drained speech can survive a failed deep generator.
        supplied = record(manager, state='failed')
        supplied['context'] = replace(supplied['context'], session_id='other-session')
        assert await archive_playback_record(manager, supplied)
        assert len(store.refresh()['eventIds']) == 2 and await manager.close()
    asyncio.run(check())


@pytest.mark.parametrize('field,value', [('generationState', 'cancelled'), ('cleanupConfirmed', False)])
def test_cancelled_or_unclosed_turn_cannot_archive(tmp_path, field, value):
    async def check():
        manager, store, _, _ = await make(tmp_path)
        supplied = record(manager)
        supplied[field] = value
        assert not await archive_playback_record(manager, supplied) and store.refresh()['eventIds'] == []
        assert await manager.close()
    asyncio.run(check())


@pytest.mark.parametrize('change', ['text_only', 'no_identity', 'forged_request', 'missing_pause',
    'unverified_drain', 'still_owned', 'wrong_clock_generation', 'partial_synthesis', 'wrong_origin', 'stale_context'])
def test_unverified_or_partial_speech_never_becomes_memory(tmp_path, change):
    async def check():
        manager, store, _, _ = await make(tmp_path)
        supplied = record(manager)
        sentence = supplied['sentences'][0]
        if change == 'text_only':
            supplied['sentences'] = []
        elif change == 'no_identity':
            sentence.pop('playbackIdentity')
        elif change == 'forged_request':
            sentence['evidence']['requestId'] += 1
        elif change == 'missing_pause':
            sentence['evidence']['processed_frames'] -= 1
        elif change == 'unverified_drain':
            sentence['evidence']['drained'] = False
        elif change == 'still_owned':
            sentence['evidence']['owned'] = True
        elif change == 'wrong_clock_generation':
            sentence['evidence']['generation'] += 1
        elif change == 'partial_synthesis':
            supplied['summary']['played'] = False
            supplied['summary']['reason'] = 'tts_failed'
        elif change == 'wrong_origin':
            supplied['origin'] = 'vision'
        else:
            manager.invalidate()
        assert validate_playback_record(supplied, manager) is None
        assert not await archive_playback_record(manager, supplied) and store.refresh()['eventIds'] == []
        assert await manager.close()
    asyncio.run(check())


@pytest.mark.parametrize('origin', ['proactive', 'vision'])
def test_automatic_origins_archive_assistant_only_and_never_synthetic_user(tmp_path, origin):
    async def check():
        manager, store, _, _ = await make(tmp_path)
        supplied = record(manager, origin=origin)
        assert await archive_playback_record(manager, supplied)
        original = store.event(store.refresh()['eventIds'][0])
        assert original['origin'] == origin and original['userText'] == ''
        assert original['assistantText'] == 'Spoken surface.' and await manager.close()
    asyncio.run(check())


def test_optional_storage_failure_does_not_break_audio_release(tmp_path):
    async def check():
        manager, _, _, _ = await make(tmp_path)
        supplied = record(manager)
        async def failure(*args, **kwargs):
            from amika.memory.errors import MemoryError
            raise MemoryError('MEMORY_STORAGE')
        manager.archive = failure
        before = deepcopy(supplied['summary'])
        assert not await archive_playback_record(manager, supplied)
        assert supplied['summary'] == before and await manager.close()
    asyncio.run(check())
