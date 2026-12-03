"""Pure worker speech scheduling and immutable GUI-handshake fixtures."""

import asyncio
from dataclasses import replace
from io import BytesIO
from threading import Event
import wave

import pytest

from amika.audio.decode import AudioDecodeError, decode_audio
from amika.conversation import speech as speech_module, text_chat
from amika.conversation.coordinator import StageError
from amika.conversation.speech import SpeechPacket, SpeechSession
from amika.conversation.text_chat import StreamMailbox, chat_command, stream_chat
from amika.providers import ProviderError
from amika.providers.tts import FISH_PCM_SAMPLE_RATE, FishAudio
from test_coordinator import FixtureRegistry, deep, surface


def wav():
    output = BytesIO()
    with wave.open(output, 'wb') as encoded:
        encoded.setnchannels(1)
        encoded.setsampwidth(2)
        encoded.setframerate(24000)
        encoded.writeframes(b'\x01\x02' * 2400)
    return output.getvalue()


def sentence(text='First sentence.', *, part='surface', segment='same-segment'):
    return {'type': 'sentence', 'text': text, 'emotion': 'sayang',
        'speechEmotion': 'compassionate', 'stage': part, 'partId': 'turn:' + part,
        'segmentId': segment, 'register': 'intimate', 'pauseBeforeMs': 100, 'pauseAfterMs': 200}


def command(*, voice=True):
    return chat_command('turn', 1, [{'role': 'user', 'content': 'Question'}], voice=voice)


async def ready(predicate):
    async def wait():
        while not predicate():
            await asyncio.sleep(.001)
    await asyncio.wait_for(wait(), 3)


class Voice:
    def __init__(self, events=None, failure=None):
        self.events = events if events is not None else [{'type': 'audio', 'format': 'wav', 'data': wav()}]
        self.failure = failure
        self.requests = []
        self.closed = 0

    async def stream(self, request):
        self.requests.append(request)
        try:
            for event in self.events:
                yield event
                await asyncio.sleep(0)
            if self.failure is not None:
                raise self.failure
        finally:
            self.closed += 1


class Registry(FixtureRegistry):
    def __init__(self, voice=None, *, configured=True):
        super().__init__(surface('say+think', 'First sentence.'),
            deep('First sentence. Second answer.'))
        self.voice = (voice or Voice()) if configured else None
        self.registry_closed = False

    def get(self, role):
        return self.voice if role == 'tts' else super().get(role)

    async def aclose(self):
        self.registry_closed = True


class ProgressiveFish(FishAudio):
    def __init__(self, prefix, suffix=(), *, wait_for_cancel=False):
        self._params = {'progressivePlayback': True}
        self.prefix, self.suffix = prefix, suffix
        self.wait_for_cancel = wait_for_cancel
        self.allow_tail = asyncio.Event()
        self.requests = []
        self.closed = False

    async def stream(self, request):
        self.requests.append(request)
        try:
            for data in self.prefix:
                yield {'type': 'audio', 'data': data, 'format': 'pcm', 'sampleRate': FISH_PCM_SAMPLE_RATE}
            if self.wait_for_cancel:
                await request['cancel_event'].wait()
            elif self.suffix:
                await self.allow_tail.wait()
                for data in self.suffix:
                    yield {'type': 'audio', 'data': data, 'format': 'pcm', 'sampleRate': FISH_PCM_SAMPLE_RATE}
        finally:
            self.closed = True


def session(registry=None):
    selected = command()
    mailbox = StreamMailbox(selected)
    mailbox.bind()
    return SpeechSession(selected, mailbox, registry or Registry()), mailbox


async def acknowledge(mailbox):
    await ready(lambda: mailbox._audio is not None)
    update = mailbox.drain()
    packet = update.audio[0]
    assert mailbox.claim_audio(packet)
    assert mailbox.audio_result(packet.request_id, True, 'played')
    return packet, update


def test_sequential_requests_keep_global_sentence_index_and_distinct_packet_owners():
    async def run():
        registry = Registry()
        owner, mailbox = session(registry)
        owner.enqueue(sentence('One. Two.'))
        owner.enqueue(sentence('Third.', part='deep'))
        owner.end_generation()
        task = asyncio.create_task(owner.run())
        await ready(lambda: mailbox._audio is not None)
        assert len(registry.voice.requests) == 1 and not task.done()
        first, _ = await acknowledge(mailbox)
        second, _ = await acknowledge(mailbox)
        await task
        assert [item['sentenceIndex'] for item in registry.voice.requests] == [0, 2]
        assert all(item['emotion'] == 'sayang' and item['speechEmotion'] == 'compassionate'
            for item in registry.voice.requests)
        assert first.segment_id == second.segment_id
        assert first.speech_id == second.speech_id == 'turn:speech'
        assert [first.request_id, second.request_id] == [1, 2]
        assert first.cue['partId'] == 'turn:surface' and second.cue['partId'] == 'turn:deep'
        assert (first.pause_before_ms, first.pause_after_ms) == (100, 200)
        assert first.pcm == second.pcm == b'\x01\x02' * 2400
        assert registry.voice.closed == 2 and owner.finish()['playedSegments'] == 2
        assert owner.finish()['played'] is True
        with pytest.raises(TypeError):
            first.cue['emotion'] = 'marah'
        assert 'pcm=' not in repr(first) and 'rhythm' not in repr(first)
    asyncio.run(run())


def test_generation_finishes_while_device_ack_is_pending_and_turn_stays_owned():
    async def run():
        registry = Registry()
        selected = command()
        mailbox = StreamMailbox(selected)
        task = asyncio.create_task(stream_chat(selected, mailbox, lambda: registry))
        await ready(lambda: mailbox._audio is not None and len(registry.requests) == 2)
        first, update = await acknowledge(mailbox)
        assert any(event['type'] == 'conversation_done' for event in update.metadata)
        assert not task.done() and mailbox._terminal is None
        second, _ = await acknowledge(mailbox)
        await task
        final = mailbox.drain()
        assert final.state == 'completed' and mailbox.cleanup_confirmed
        assert first.cue['stage'] == 'surface' and second.cue['stage'] == 'deep'
        assert [item['text'] for item in registry.voice.requests] == ['First sentence.', 'Second answer.']
        assert registry.registry_closed
    asyncio.run(run())


def test_progressive_fish_publishes_prebuffer_while_tail_is_gated():
    async def run():
        prefix = b'\x11\x23' * 5292
        suffix = b'\x13\x18' * 4000
        fish = ProgressiveFish((prefix[:-1], prefix[-1:]), (suffix,))
        owner, mailbox = session(Registry(fish))
        task = asyncio.create_task(owner.say(sentence()))
        await ready(lambda: mailbox._audio is not None)
        packet = mailbox.drain().audio[0]
        assert packet.sample_rate == FISH_PCM_SAMPLE_RATE and packet.voice_frames == 5292
        assert fish.requests[0]['progressivePlayback'] is True
        assert not fish.closed and not packet.feed.sealed and not task.done()
        assert mailbox.claim_audio(packet)
        assert not mailbox.audio_result(packet.request_id, True, 'played')
        fish.allow_tail.set()
        await ready(lambda: packet.feed.sealed)
        assert fish.closed and packet.feed.complete_pcm() == prefix + suffix
        assert not task.done()  # Receipt requires the device, even after provider EOF.
        assert mailbox.audio_result(packet.request_id, True, 'played')
        await task
        result = owner.finish()
        assert result['played'] and result['playedSegments'] == 1
    asyncio.run(run())


def test_short_progressive_fish_sentence_is_playable_after_a_clean_finish():
    async def run():
        pcm = b'\x12\x34' * 800
        fish = ProgressiveFish((pcm,))
        owner, mailbox = session(Registry(fish))
        task = asyncio.create_task(owner.say(sentence()))
        packet, _ = await acknowledge(mailbox)
        await task
        assert packet.feed.sealed and packet.feed.complete_pcm() == pcm
        assert fish.closed and owner.finish()['played'] is True
    asyncio.run(run())


def test_mute_cancels_an_open_progressive_fish_sentence_and_rejects_ack():
    async def run():
        fish = ProgressiveFish((b'\x12\x34' * 5292,), wait_for_cancel=True)
        owner, mailbox = session(Registry(fish))
        task = asyncio.create_task(owner.say(sentence()))
        await ready(lambda: mailbox._audio is not None)
        packet = mailbox.drain().audio[0]
        assert mailbox.claim_audio(packet)
        mailbox.mute_voice()
        await asyncio.wait_for(task, 1)
        assert fish.closed and packet.feed.cancelled and not packet.feed.sealed
        assert not mailbox.audio_result(packet.request_id, True, 'played')
        assert owner.finish()['reason'] == 'muted'
    asyncio.run(run())


def test_truncated_progressive_fish_pcm_never_generates_a_receipt():
    async def run():
        fish = ProgressiveFish((b'\x01\x02\x03',))
        owner, mailbox = session(Registry(fish))
        await owner.say(sentence())
        assert fish.closed and not mailbox.drain().audio
        assert owner.finish()['reason'] == 'audio_stream_invalid'
    asyncio.run(run())


@pytest.mark.parametrize('events', [[], [{'type': 'text', 'data': b'a', 'format': 'wav'}],
    [{'type': 'audio', 'data': bytearray(b'a'), 'format': 'wav'}],
    [{'type': 'audio', 'data': b'broken', 'format': 'wav'}],
    [{'type': 'audio', 'data': wav(), 'format': 'pcm'}],
    [{'type': 'audio', 'data': wav(), 'format': 'wav'}, {'type': 'audio', 'data': b'a', 'format': 'mp3'}]])
def test_malformed_or_unsupported_audio_never_invents_playback(events):
    async def run():
        owner, mailbox = session(Registry(Voice(events)))
        await owner.say(sentence())
        update = mailbox.drain()
        assert not update.audio and all(event['type'] != 'speech_played' for event in update.metadata)
        assert any(event['type'] == 'speech_error' for event in update.metadata)
        assert owner.finish()['played'] is False
    asyncio.run(run())


@pytest.mark.parametrize('registry', [Registry(configured=False),
    Registry(Voice([], ProviderError('SERVER')))])
def test_voice_unconfigured_or_failed_preserves_completed_text(registry):
    async def run():
        selected = command()
        mailbox = StreamMailbox(selected)
        await stream_chat(selected, mailbox, lambda: registry)
        final = mailbox.drain()
        assert final.state == 'completed' and final.delta == 'First sentence. Second answer.'
        assert any(event['type'] == 'speech_error' for event in final.metadata)
        assert not any(event['type'] == 'speech_played' for event in final.metadata)
        assert mailbox.cleanup_confirmed and registry.registry_closed
    asyncio.run(run())


def test_mute_during_synthesis_cancels_only_voice_and_skips_queued_sentences():
    async def run():
        class Gated(Voice):
            async def stream(self, request):
                self.requests.append(request)
                try:
                    await request['cancel_event'].wait()
                    yield {'type': 'audio', 'data': wav(), 'format': 'wav'}
                finally:
                    self.closed += 1
        voice = Gated()
        owner, mailbox = session(Registry(voice))
        owner.enqueue(sentence())
        owner.enqueue(sentence('Queued answer.', part='deep'))
        owner.end_generation()
        task = asyncio.create_task(owner.run())
        await ready(lambda: len(voice.requests) == 1)
        mailbox.mute_voice()
        await task
        assert voice.closed == 1 and len(voice.requests) == 1
        assert not mailbox.is_set() and mailbox.voice_muted and mailbox._audio is None
        assert owner.finish()['reason'] == 'muted' and owner.played == 0
    asyncio.run(run())


def test_turn_cancel_during_synthesis_closes_provider_and_stops_queued_voice():
    async def run():
        class Gated(Voice):
            async def stream(self, request):
                self.requests.append(request)
                try:
                    await request['cancel_event'].wait()
                    yield {'type': 'audio', 'data': wav(), 'format': 'wav'}
                finally:
                    self.closed += 1
        voice = Gated()
        owner, mailbox = session(Registry(voice))
        owner.enqueue(sentence())
        owner.enqueue(sentence('Queued answer.', part='deep'))
        owner.end_generation()
        task = asyncio.create_task(owner.run())
        await ready(lambda: len(voice.requests) == 1)
        mailbox.cancel()
        with pytest.raises(ProviderError) as caught:
            await task
        assert caught.value.code == 'ABORTED'
        assert voice.closed == 1 and len(voice.requests) == 1 and mailbox._audio is None
    asyncio.run(run())


@pytest.mark.parametrize('muted', [False, True])
def test_cancel_or_mute_pending_packet_discards_pcm_and_rejects_late_ack(muted):
    async def run():
        owner, mailbox = session()
        task = asyncio.create_task(owner.say(sentence()))
        await ready(lambda: mailbox._audio is not None)
        packet = mailbox.drain().audio[0]
        assert mailbox.claim_audio(packet)
        mailbox.mute_voice() if muted else mailbox.cancel()
        await task
        assert mailbox._audio is None and mailbox._admitted_audio is None
        assert not mailbox.audio_result(packet.request_id, True, 'played')
        assert not mailbox.claim_audio(packet)
        assert owner.played == 0 and owner.finish()['played'] is False
    asyncio.run(run())


def test_cancelled_decoder_is_joined_before_its_worker_owner_is_released(monkeypatch):
    entered, release, exited = Event(), Event(), Event()
    def gated(data, audio_format, cancel_event):
        entered.set()
        assert release.wait(3)
        try:
            return decode_audio(data, audio_format, cancel_event)
        finally:
            exited.set()
    monkeypatch.setattr(speech_module, 'decode_audio', gated)
    async def run():
        owner, mailbox = session()
        task = asyncio.create_task(owner.say(sentence()))
        await ready(entered.is_set)
        task.cancel()
        await asyncio.sleep(.01)
        assert not task.done() and mailbox.voice_muted and not exited.is_set()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert exited.is_set() and mailbox._audio is None and owner.played == 0
    try:
        asyncio.run(run())
    finally:
        release.set()


@pytest.mark.parametrize('muted', [False, True])
def test_mute_or_turn_cancel_during_decode_never_publishes_late_pcm(monkeypatch, muted):
    entered, release, exited = Event(), Event(), Event()
    def gated(data, audio_format, cancel_event):
        entered.set()
        assert release.wait(3)
        try:
            return decode_audio(data, audio_format, cancel_event)
        finally:
            exited.set()
    monkeypatch.setattr(speech_module, 'decode_audio', gated)
    async def run():
        owner, mailbox = session()
        task = asyncio.create_task(owner.say(sentence()))
        await ready(entered.is_set)
        mailbox.mute_voice() if muted else mailbox.cancel()
        assert not task.done()
        release.set()
        if muted:
            await task
            assert owner.finish()['reason'] == 'muted'
        else:
            with pytest.raises(ProviderError) as caught:
                await task
            assert caught.value.code == 'ABORTED'
        assert exited.is_set() and mailbox._audio is None and owner.played == 0
    try:
        asyncio.run(run())
    finally:
        release.set()


def test_playback_timeout_mutes_voice_and_never_acknowledges_speech(monkeypatch):
    async def timed_out(self, timeout):
        raise TimeoutError()
    monkeypatch.setattr(StreamMailbox, 'wait_audio', timed_out)
    async def run():
        owner, mailbox = session()
        await owner.say(sentence())
        update = mailbox.drain()
        assert mailbox.voice_muted and owner.played == 0
        assert any(event['type'] == 'voice_cancel' and event['code'] == 'playback_timeout'
            for event in update.metadata)
        assert not any(event['type'] == 'speech_played' for event in update.metadata)
        assert owner.finish()['reason'] == 'playback_timeout'
    asyncio.run(run())


@pytest.mark.parametrize('iteration_error', [False, True])
def test_failed_provider_close_is_authoritative_and_is_not_retried(iteration_error):
    async def run():
        class Iterator:
            def __init__(self):
                self.sent = False
                self.closes = 0
            def __aiter__(self):
                return self
            async def __anext__(self):
                if iteration_error:
                    raise ProviderError('SERVER')
                if self.sent:
                    raise StopAsyncIteration()
                self.sent = True
                return {'type': 'audio', 'data': wav(), 'format': 'wav'}
            async def aclose(self):
                self.closes += 1
                if self.closes == 1:
                    raise RuntimeError('private vendor credential')
        iterator = Iterator()
        class Provider:
            def stream(self, request):
                return iterator
        registry = Registry(Provider())
        selected = command()
        mailbox = StreamMailbox(selected)
        await stream_chat(selected, mailbox, lambda: registry)
        final = mailbox.drain()
        assert final.state == 'failed' and final.code == 'CLEANUP'
        assert mailbox.cleanup_confirmed is False and mailbox.retained_owners == [iterator]
        assert iterator.closes == 1 and registry.registry_closed
        assert not final.audio and 'private vendor' not in repr(final)
    asyncio.run(run())


def test_sibling_playback_cleanup_failure_overrides_an_earlier_generation_error(monkeypatch):
    async def generation_failure(*args):
        raise ProviderError('BAD_RESPONSE')
    class FailedPlayback(SpeechSession):
        async def run(self):
            raise StageError('CLEANUP')
    monkeypatch.setattr(text_chat, '_consume_conversation', generation_failure)
    monkeypatch.setattr(text_chat, 'SpeechSession', FailedPlayback)
    async def run():
        selected = command()
        mailbox = StreamMailbox(selected)
        await stream_chat(selected, mailbox, Registry)
        final = mailbox.drain()
        assert final.state == 'failed' and final.code == 'CLEANUP'
        assert mailbox.cleanup_confirmed is False and mailbox.retained_owners == []
    asyncio.run(run())


def packet(request=1):
    decoded = decode_audio(wav(), 'wav')
    return SpeechPacket('turn', 1, request, 'turn:speech', 'segment', decoded.pcm,
        24000, 1, 0, 200, {'emotion': 'sayang', 'stage': 'surface', 'partId': 'turn:surface',
            'register': 'casual', 'rhythm': decoded.rhythm})


def test_audio_mailbox_requires_opt_in_and_exact_one_shot_delivered_packet():
    async def run():
        value = packet()
        off = StreamMailbox(command(voice=False))
        off.bind()
        with pytest.raises(ProviderError):
            off.publish_audio(value)
        assert not off.claim_audio(value)
        mailbox = StreamMailbox(command())
        mailbox.bind()
        assert mailbox.publish_audio(value)
        assert not mailbox.claim_audio(value)
        assert not mailbox.audio_result(1, True, 'played')
        assert mailbox.drain().audio == (value,)
        assert not mailbox.claim_audio(replace(value))
        assert mailbox.claim_audio(value) and not mailbox.claim_audio(value)
        assert not mailbox.audio_result(True, True, 'played')
        assert not mailbox.audio_result(2, True, 'played')
        assert not mailbox.audio_result(1, True, 'cancelled')
        assert mailbox.audio_result(1, True, 'played')
        assert await mailbox.wait_audio(.1) == (True, 'played')
        assert not mailbox.claim_audio(value)
        with pytest.raises(ProviderError):
            mailbox.publish_audio(value)
        newer = packet(2)
        assert mailbox.publish_audio(newer)
        assert mailbox.drain().audio == (newer,)
        assert not mailbox.claim_audio(value) and mailbox.claim_audio(newer)
        assert mailbox.audio_result(2, False, 'device_failed')
        assert await mailbox.wait_audio(.1) == (False, 'device_failed')
    asyncio.run(run())


@pytest.mark.parametrize('voice', [1, 0, None, 'false', [], {}])
def test_voice_command_requires_an_explicit_boolean(voice):
    with pytest.raises(ProviderError) as caught:
        command(voice=voice)
    assert caught.value.code == 'BAD_REQUEST'


def test_silent_sentence_never_uses_tts_and_queue_remains_bounded():
    async def run():
        registry = Registry()
        owner, _ = session(registry)
        await owner.say(sentence('...'))
        assert registry.voice.requests == [] and owner.finish()['reason'] == 'silent'
        for _ in range(2048):
            owner.enqueue(sentence())
        with pytest.raises(ProviderError):
            owner.enqueue(sentence())
    asyncio.run(run())


def test_decoding_failure_code_is_safe_and_provider_owner_is_closed(monkeypatch):
    def fail(*args):
        raise AudioDecodeError('audio_duration_invalid')
    monkeypatch.setattr(speech_module, 'decode_audio', fail)
    async def run():
        registry = Registry()
        owner, mailbox = session(registry)
        await owner.say(sentence())
        update = mailbox.drain()
        assert registry.voice.closed == 1 and mailbox._audio is None
        assert update.metadata[-1]['code'] == 'audio_duration_invalid'
    asyncio.run(run())
