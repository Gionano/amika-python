"""Native PTT transcription with deterministic worker/provider fixtures only."""

import asyncio
from dataclasses import FrozenInstanceError
from io import BytesIO
from threading import Event
import time
import wave

import pytest

from amika.conversation import voice_input
from amika.conversation.automation import Cancellation
from amika.conversation.voice_input import (HALLUCINATIONS, MAX_PCM_BYTES,
    MAX_TRANSCRIPT_BYTES, MIN_PCM_BYTES, SpeechInputService, admitted_transcript)
from amika.core.messages import Command
from amika.core.worker import AsyncWorker
from amika.providers import ProviderError
from amika.providers.errors import ProviderCleanupError


def command(pcm=b'\x01\x02' * 8000, *, identity='capture-1', generation=1):
    return Command('voice_input', identity, generation, {'pcm': pcm})


class Provider:
    def __init__(self, response=None, failure=None):
        self.response = response if response is not None else {'text': 'Actual user sentence.'}
        self.failure = failure
        self.requests = []

    async def transcribe(self, request):
        self.requests.append(request)
        if self.failure is not None:
            raise self.failure
        return self.response


class Registry:
    def __init__(self, provider=None, *, available=True, cleanup_error=False):
        self.provider = (provider or Provider()) if available else None
        self.cleanup_error = cleanup_error
        self.slots, self.closed, self.close_count = [], False, 0

    def get(self, slot):
        self.slots.append(slot)
        return self.provider if slot == 'stt' else None

    async def aclose(self):
        self.close_count += 1
        if self.cleanup_error:
            raise RuntimeError('private-key private-provider')
        self.closed = True


def run(registry=None, selected=None):
    registry = registry or Registry()
    service = SpeechInputService(lambda: registry)
    return service, asyncio.run(service.handle(selected or command()))


@pytest.mark.parametrize('size', [MIN_PCM_BYTES, MAX_PCM_BYTES])
def test_pcm_boundaries_make_exact_in_memory_wav_for_saved_stt_only(size):
    pcm = b'\x01\x02' * (size // 2)
    registry = Registry()
    service, result = run(registry, command(pcm))
    assert result.state == 'completed' and result.text == 'Actual user sentence.' and result.code is None
    assert registry.slots == ['stt'] and registry.closed and not service.active
    request = registry.provider.requests[0]
    with wave.open(BytesIO(request['audio']), 'rb') as source:
        assert source.getframerate() == 16000 and source.getnchannels() == 1 and source.getsampwidth() == 2
        assert source.getnframes() == size // 2 and source.readframes(source.getnframes()) == pcm
    assert request['mime'] == 'audio/wav' and request['filename'] == 'audio.wav'
    assert request['_nativeCleanup'] is True and request['timeouts']['totalMs'] == 30000
    assert request['cancel_event'] is service.cancellation
    assert 'Actual user sentence' not in repr(result) and 'pcm' not in repr(command(pcm))
    with pytest.raises(FrozenInstanceError):
        result.text = 'changed'


@pytest.mark.parametrize('selected', [
    Command('voice_input', 'capture', 1, {'pcm': bytes(MIN_PCM_BYTES - 2)}),
    Command('voice_input', 'capture', 1, {'pcm': bytes(MAX_PCM_BYTES + 2)}),
    Command('voice_input', 'capture', 1, {'pcm': bytes(MIN_PCM_BYTES + 1)}),
    Command('voice_input', 'capture', 1, {'pcm': 'encoded'}),
    Command('voice_input', 'capture', 1, {'pcm': bytes(MIN_PCM_BYTES), 'rate': 44100}),
    Command('voice_input', 'capture', 1, {}), Command('text_chat', 'capture', 1, {'pcm': bytes(MIN_PCM_BYTES)}),
    Command('voice_input', '', 1, {'pcm': bytes(MIN_PCM_BYTES)}),
    Command('voice_input', '\ud800', 1, {'pcm': bytes(MIN_PCM_BYTES)}),
    Command('voice_input', 'capture', True, {'pcm': bytes(MIN_PCM_BYTES)}),
    Command('voice_input', 'capture', 0, {'pcm': bytes(MIN_PCM_BYTES)})])
def test_invalid_native_input_never_opens_registry(selected):
    calls = []
    service = SpeechInputService(lambda: calls.append('unexpected'))
    result = asyncio.run(service.handle(selected))
    assert result.state == 'failed' and result.code == 'BAD_REQUEST' and result.text == ''
    assert calls == [] and not service.active


def test_missing_stt_returns_unavailable_without_an_alternate_provider():
    registry = Registry(available=False)
    _, result = run(registry)
    assert result.state == 'unavailable' and result.code == 'UNCONFIGURED'
    assert result.text == '' and registry.slots == ['stt'] and registry.closed


@pytest.mark.parametrize('phrase', HALLUCINATIONS)
def test_exact_reference_hallucinations_are_noise_even_with_case_and_js_whitespace(phrase):
    assert admitted_transcript({'text': '\ufeff\u00a0' + phrase.upper() + '\u3000'}) == ''


@pytest.mark.parametrize('phrase', ['terima kasih banyak', 'Halo, ada pertanyaan.',
    'Thank you for that detail.', 'Subscribe to this channel?', 'Sampai jumpa besok.'])
def test_nonexact_phrases_are_preserved(phrase):
    assert admitted_transcript({'text': phrase}) == phrase


@pytest.mark.parametrize('text, expected', [('', ''), (' a ', ''), ('ab', ''), ('😊', ''),
    ('😊a', '😊a'), ('abc', 'abc')])
def test_minimum_three_js_utf16_units(text, expected):
    assert admitted_transcript({'text': text}) == expected


def test_no_speech_average_strictly_exceeds_half_before_noise_filtering():
    assert admitted_transcript({'text': 'Actual input.', 'segments': [{'noSpeechProb': .8},
        {'noSpeechProb': .21}]}) == ''
    assert admitted_transcript({'text': 'Actual input.', 'segments': [{'noSpeechProb': .8},
        {'noSpeechProb': .2}]}) == 'Actual input.'
    assert admitted_transcript({'text': 'Actual input.', 'segments': [{'noSpeechProb': .49}]}) == 'Actual input.'


@pytest.mark.parametrize('probability', [None, 'high', True, float('nan'), float('inf'), 10**1000])
def test_partial_or_nonfinite_confidence_does_not_filter_actual_text(probability):
    assert admitted_transcript({'text': 'Actual input.', 'segments': [{'noSpeechProb': .99},
        {'noSpeechProb': probability}]}) == 'Actual input.'


def test_utf8_transcript_limit_and_malformed_response_are_safe():
    assert admitted_transcript({'text': 'a' * MAX_TRANSCRIPT_BYTES}) == 'a' * MAX_TRANSCRIPT_BYTES
    for response in ({'text': '😊' * 8193}, {'text': '\ud800'}, {'text': 'private\0text'},
            {'text': 1}, [], {'text': 'Actual input.', 'segments': [{}] * 129},
            {'text': 'Actual input.', 'segments': [None]}):
        with pytest.raises(ProviderError) as caught:
            admitted_transcript(response)
        assert caught.value.code == 'BAD_RESPONSE' and 'private' not in str(caught.value)


@pytest.mark.parametrize('response', [{'text': 'thank you'}, {'text': 'ab'},
    {'text': 'Noise.', 'segments': [{'noSpeechProb': .9}]}])
def test_noise_is_a_successful_empty_transcript(response):
    registry = Registry(Provider(response))
    _, result = run(registry)
    assert result.state == 'completed' and result.text == '' and result.code is None and registry.closed


def test_provider_failure_closes_registry_and_carries_only_safe_code():
    registry = Registry(Provider(failure=ProviderError('AUTH')))
    service, result = run(registry)
    assert result.state == 'failed' and result.code == 'AUTH' and result.text == ''
    assert registry.closed and not service.cleanup_failed and not result.retained_owners


def test_registry_cleanup_failure_invalidates_transcript_and_blocks_new_input():
    registry = Registry(cleanup_error=True)
    service, result = run(registry)
    assert result.code == 'CLEANUP' and result.text == '' and service.cleanup_failed
    assert result.retained_owners == (registry,) and service.retained_owners == [registry]
    assert registry.close_count == 1 and 'private' not in repr(result)
    result = asyncio.run(service.handle(command(identity='capture-2', generation=2)))
    assert result.code == 'CLEANUP' and registry.close_count == 1 and len(registry.provider.requests) == 1


def test_nested_cleanup_retains_actual_response_owner():
    owner = object()
    registry = Registry(Provider(failure=ProviderCleanupError(owner)))
    service, result = run(registry)
    assert service.cleanup_failed and service.retained_owners == [owner]
    assert result.retained_owners == (owner,) and result.text == '' and registry.closed


def test_pre_cancelled_input_never_opens_registry():
    calls = []
    service = SpeechInputService(lambda: calls.append('unexpected'))
    service.cancellation.cancel()
    result = asyncio.run(service.handle(command()))
    assert result.state == 'cancelled' and result.code == 'ABORTED' and calls == []


@pytest.mark.parametrize('by_task', [False, True])
def test_cooperative_cancellation_drains_provider_before_returning(by_task):
    async def check():
        entered, exited = asyncio.Event(), asyncio.Event()
        class Waiting(Provider):
            async def transcribe(self, request):
                try:
                    entered.set()
                    await asyncio.Event().wait()
                finally:
                    exited.set()
        registry = Registry(Waiting())
        service = SpeechInputService(lambda: registry)
        task = asyncio.create_task(service.handle(command()))
        await entered.wait()
        if by_task:
            task.cancel()
        else:
            service.cancellation.cancel()
        result = await task
        assert result.state == 'cancelled' and result.code == 'ABORTED' and result.text == ''
        assert exited.is_set() and registry.closed and not service.active
    asyncio.run(check())


def test_deadline_invalidates_late_transcript_and_drains_provider(monkeypatch):
    monkeypatch.setattr(voice_input, 'STT_TIMEOUT_SECONDS', .02)
    async def check():
        exited = asyncio.Event()
        class Waiting(Provider):
            async def transcribe(self, request):
                try:
                    await asyncio.sleep(1)
                    return {'text': 'Late input.'}
                finally:
                    exited.set()
        registry = Registry(Waiting())
        service = SpeechInputService(lambda: registry)
        result = await service.handle(command())
        assert result.state == 'failed' and result.code == 'TIMEOUT' and result.text == ''
        assert exited.is_set() and registry.closed and not service.cleanup_failed
    asyncio.run(check())


def test_future_cancellation_still_records_failed_cleanup_owner():
    entered = Event()
    class Waiting(Provider):
        async def transcribe(self, request):
            entered.set()
            await asyncio.Event().wait()
    registry = Registry(Waiting(), cleanup_error=True)
    service = SpeechInputService(lambda: registry)
    worker = AsyncWorker(service.handle, capacity=1).start()
    try:
        future = worker.submit(command())
        assert entered.wait(2)
        assert future.cancel()
        deadline = time.monotonic() + 3
        while service.active and time.monotonic() < deadline:
            time.sleep(.005)
        assert future.cancelled() and service.cleanup_failed and service.retained_owners == [registry]
        assert not service.active and registry.close_count == 1
    finally:
        assert worker.close(timeout=3)


def test_overlapping_cancelled_future_cannot_start_another_provider_before_cleanup():
    async def check():
        entered, release = asyncio.Event(), asyncio.Event()
        class Waiting(Provider):
            async def transcribe(self, request):
                entered.set()
                await release.wait()
                return {'text': 'First input.'}
        registry = Registry(Waiting())
        service = SpeechInputService(lambda: registry)
        first = asyncio.create_task(service.handle(command()))
        await entered.wait()
        result = await service.handle(command(identity='capture-2', generation=2))
        assert result.code == 'BUSY' and registry.slots == ['stt']
        release.set()
        assert (await first).text == 'First input.'
    asyncio.run(check())


def test_service_snapshots_cancellation_for_its_owned_input():
    async def check():
        entered, release = asyncio.Event(), asyncio.Event()
        class Waiting(Provider):
            async def transcribe(self, request):
                entered.set()
                await release.wait()
                return {'text': 'Actual input.'}
        registry = Registry(Waiting())
        service = SpeechInputService(lambda: registry)
        original = service.cancellation
        task = asyncio.create_task(service.handle(command()))
        await entered.wait()
        service.cancellation = Cancellation()
        original.cancel()
        release.set()
        result = await task
        assert result.code == 'ABORTED' and result.text == ''
    asyncio.run(check())
