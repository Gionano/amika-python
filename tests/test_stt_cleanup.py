"""Actual native STT adapter bounds and response cleanup against HTTP fixtures."""

import asyncio
import json

import httpx
import pytest

from amika.conversation.automation import Cancellation
from amika.conversation.voice_input import SpeechInputService
from amika.core.messages import Command
from amika.providers import ProviderError, ProviderRegistry
from amika.providers.errors import ProviderCleanupError
from test_providers import Chunks, config


def document():
    return config(profile={'flags': {'supportsStt': True, 'supportsVerboseStt': True}}, slot='stt')


def request(**updates):
    return {'audio': b'fixture', 'filename': 'audio.wav', 'mime': 'audio/wav', '_nativeCleanup': True, **updates}


def test_native_stt_keeps_multipart_and_normalized_confidence_fields():
    async def check():
        sent, streams = [], []
        def handler(value):
            sent.append(value.content)
            stream = Chunks(json.dumps({'text': 'Actual input.', 'duration': 1,
                'segments': [{'text': 'Actual input.', 'no_speech_prob': .1,
                    'avg_logprob': -.2, 'compression_ratio': 1.2}]}).encode())
            streams.append(stream)
            return httpx.Response(200, stream=stream)
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            provider = ProviderRegistry(document(), None, client=client).get('stt')
            result = await provider.transcribe(request())
            assert result == {'text': 'Actual input.', 'durationMs': 1000,
                'segments': [{'text': 'Actual input.', 'noSpeechProb': .1,
                    'avgLogprob': -.2, 'compressionRatio': 1.2}]}
            assert b'name="file"' in sent[0] and b'filename="audio.wav"' in sent[0]
            assert b'audio/wav' in sent[0] and b'verbose_json' in sent[0] and streams[0].closed
    asyncio.run(check())


@pytest.mark.parametrize('payload', [{'text': 'x' * 32769}, {'text': '\ud800'},
    {'text': 'Actual\0input'}, {'text': 'Actual input.', 'segments': [{}] * 129},
    {'text': 'Actual input.', 'segments': [{'text': 'x' * 32769}]},
    {'text': 'Actual input.', 'segments': [{'text': 'x' * 17000}] * 2},
    {'text': 'Actual input.', 'segments': [{'text': '\ud800'}]},
    {'text': 'Actual input.', 'segments': [{'text': 1}]},
    {'text': 'Actual input.', 'segments': {}}, {'text': 'Actual input.', 'unknown': 'x' * 270000},
    {'text': 'Actual input.', 'segments': [{'no_speech_prob': float('nan')}]}])
def test_native_result_admission_is_bounded_and_safe(payload):
    async def check():
        stream = Chunks(json.dumps(payload).encode())
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _: httpx.Response(200, stream=stream))) as client:
            provider = ProviderRegistry(document(), None, client=client).get('stt')
            with pytest.raises(ProviderError) as caught:
                await provider.transcribe(request())
            assert caught.value.code == 'BAD_RESPONSE' and stream.closed
    asyncio.run(check())


def test_generic_default_keeps_legacy_admission_semantics():
    async def check():
        data = {'text': 'x' * 32769, 'segments': [{'text': 1}]}
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _: httpx.Response(200, json=data))) as client:
            provider = ProviderRegistry(document(), None, client=client).get('stt')
            result = await provider.transcribe(request(_nativeCleanup=False))
            assert len(result['text']) == 32769 and result['segments'] == [{'text': ''}]
    asyncio.run(check())


def test_failed_natural_http_close_retains_actual_response_before_result():
    class Failed(Chunks):
        async def aclose(self):
            raise RuntimeError('private-provider private-key')
    async def check():
        response = httpx.Response(200, stream=Failed(b'{"text":"Actual input."}'))
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _: response)) as client:
            provider = ProviderRegistry(document(), None, client=client).get('stt')
            with pytest.raises(ProviderCleanupError) as caught:
                await provider.transcribe(request())
            assert caught.value.owner is response and caught.value.code == 'CLEANUP'
            assert 'private' not in str(caught.value)
    asyncio.run(check())


@pytest.mark.parametrize('failed_close', [False, True])
def test_cancel_pending_http_body_waits_for_response_cleanup(failed_close):
    async def check():
        entered, cancelled = asyncio.Event(), Cancellation()
        class Waiting(Chunks):
            async def __aiter__(self):
                entered.set()
                await asyncio.Event().wait()
                yield b'unreachable'

            async def aclose(self):
                if failed_close:
                    raise RuntimeError('private')
                self.closed = True
        stream = Waiting()
        response = httpx.Response(200, stream=stream)
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _: response)) as client:
            provider = ProviderRegistry(document(), None, client=client).get('stt')
            task = asyncio.create_task(provider.transcribe(request(cancel_event=cancelled)))
            await entered.wait()
            cancelled.cancel()
            with pytest.raises(ProviderCleanupError if failed_close else ProviderError) as caught:
                await task
            assert caught.value.code == ('CLEANUP' if failed_close else 'ABORTED')
            if failed_close:
                assert caught.value.owner is response
            else:
                assert stream.closed
    asyncio.run(check())


def test_service_ledger_keeps_failed_actual_http_owner():
    class Failed(Chunks):
        async def aclose(self):
            raise RuntimeError('private')
    async def check():
        response = httpx.Response(200, stream=Failed(b'{"text":"Actual input."}'))
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _: response)) as client:
            registry = ProviderRegistry(document(), None, client=client)
            service = SpeechInputService(lambda: registry)
            result = await service.handle(Command('voice_input', 'capture', 1, {'pcm': bytes(16000)}))
            assert result.code == 'CLEANUP' and result.text == ''
            assert service.cleanup_failed and service.retained_owners == [response]
    asyncio.run(check())
