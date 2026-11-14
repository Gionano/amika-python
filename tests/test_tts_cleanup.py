"""TTS cleanup failures survive streaming, deadlines, and cancellation."""

import asyncio

import httpx
import pytest

from amika.providers import ProviderError, ProviderRegistry
from amika.providers.errors import ProviderCleanupError
from test_providers import Chunks, FakeWs, Secrets, config


class FailedSocket(FakeWs):
    def __init__(self):
        super().__init__([{'event': 'audio', 'audio': b'audio'}, {'event': 'finish'}])
        self.closes = 0

    async def __aexit__(self, *args):
        self.closes += 1
        raise RuntimeError('private-key private-provider')


@pytest.mark.parametrize('early', [True, False])
def test_fish_failed_socket_close_is_authoritative_without_retry(early):
    async def run():
        socket = FailedSocket()
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _: httpx.Response(500))) as client:
            provider = ProviderRegistry(config('fishAudio', slot='tts'), None, client=client,
                ws_connect=lambda *args, **kwargs: socket).get('tts')
            stream = provider.stream({'text': 'Hello.'})
            assert (await anext(stream))['type'] == 'audio'
            with pytest.raises(ProviderCleanupError) as caught:
                if early:
                    await stream.aclose()
                else:
                    await anext(stream)
            assert caught.value.owner is socket and caught.value.code == 'CLEANUP'
            assert socket.closes == 1 and 'private' not in str(caught.value)
            await stream.aclose()
            assert socket.closes == 1
    asyncio.run(run())


@pytest.mark.parametrize('early', [True, False])
def test_eleven_failed_response_close_is_retained(early):
    class FailedBytes(Chunks):
        async def aclose(self):
            raise RuntimeError('private-key private-provider')
    async def run():
        response = httpx.Response(200, headers={'content-type': 'audio/mpeg'}, stream=FailedBytes(b'audio'))
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _: response)) as client:
            provider = ProviderRegistry(config('elevenLabs', model='eleven_v3',
                params={'voice': 'voice-id'}, slot='tts'), Secrets({'apiKey': 'fixture'}), client=client).get('tts')
            stream = provider.stream({'text': 'Hello.'})
            assert (await anext(stream))['type'] == 'audio'
            with pytest.raises(ProviderCleanupError) as caught:
                if early:
                    await stream.aclose()
                else:
                    await anext(stream)
            assert caught.value.owner is response and 'private' not in str(caught.value)
            await stream.aclose()
    asyncio.run(run())


@pytest.mark.parametrize('failed_close', [True, False])
def test_cooperative_synthesis_cancellation_waits_for_socket_cleanup(failed_close):
    class Socket(FailedSocket):
        async def __aiter__(self):
            await asyncio.Event().wait()
            yield b'unreachable'

        async def __aexit__(self, *args):
            self.closes += 1
            if failed_close:
                raise RuntimeError('private')
            self.closed = True
    async def run():
        socket, cancelled = Socket(), asyncio.Event()
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _: httpx.Response(500))) as client:
            provider = ProviderRegistry(config('fishAudio', slot='tts'), None, client=client,
                ws_connect=lambda *args, **kwargs: socket).get('tts')
            stream = provider.stream({'text': 'Hello.', 'cancel_event': cancelled})
            pull = asyncio.create_task(anext(stream))
            while not socket.sent:
                await asyncio.sleep(0)
            cancelled.set()
            with pytest.raises(ProviderCleanupError if failed_close else ProviderError) as caught:
                await pull
            assert caught.value.code == ('CLEANUP' if failed_close else 'ABORTED')
            assert socket.closes == 1
            if failed_close:
                assert caught.value.owner is socket
            else:
                assert socket.closed
            await stream.aclose()
    asyncio.run(run())
