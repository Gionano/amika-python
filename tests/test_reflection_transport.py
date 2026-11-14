"""Actual LLM adapters retain failed reflection response cleanup owners."""

import asyncio
import json
import time

import httpx
import pytest

from amika.conversation.automation import Cancellation
from amika.conversation.reflection import decide
from amika.core.messages import Command
from amika.providers import ProviderRegistry
from test_providers import config


@pytest.mark.parametrize('adapter', ['openaiCompatible', 'anthropicNative'])
@pytest.mark.parametrize('cancelled', [False, True])
def test_reflection_retains_actual_response_on_end_or_cancellation(adapter, cancelled):
    async def run():
        token = Cancellation()
        entered = asyncio.Event()
        text = json.dumps({'action': 'GUIDE', 'hint': 'Allow space.'})
        class Bytes(httpx.AsyncByteStream):
            async def __aiter__(self):
                entered.set()
                event = ({'choices': [{'delta': {'content': text}}]} if adapter == 'openaiCompatible'
                    else {'type': 'content_block_delta', 'delta': {'type': 'text_delta', 'text': text}})
                yield ('data: ' + json.dumps(event) + '\n\n').encode()
                if cancelled:
                    await asyncio.Event().wait()
                yield b'data: [DONE]\n\n' if adapter == 'openaiCompatible' else b'data: {"type":"message_stop"}\n\n'

            async def aclose(self):
                raise RuntimeError('private credential/provider response')
        response = httpx.Response(200, headers={'content-type': 'text/event-stream'}, stream=Bytes())
        document = config(adapter, profile={'flags': {'supportsJsonMode': True}})
        document['profiles']['voice'] = {'adapter': 'fishAudio', 'baseUrl': 'wss://voice.test/v1/tts'}
        document['slots']['tts'] = {'profile': 'voice', 'model': 's2-pro'}
        command = Command('reflection', 'reflection', 1, {'reason': 'reflection', 'request': 'Useful detail',
            'history': [{'role': 'user', 'content': 'Question'}, {'role': 'assistant', 'content': 'Answer'}],
            'vision': '', 'topics': [], 'guidance': {'hint': '', 'plan': []}, 'quietSeconds': 0})
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _: response)) as client:
            registry = ProviderRegistry(document, None, client=client)
            task = asyncio.create_task(decide(command, lambda: registry, token))
            await entered.wait()
            if cancelled:
                token.cancel()
            result = await task
            assert result.state == 'failed' and result.code == 'CLEANUP'
            assert any(owner is response for owner in result.retained_owners)
            assert result.decision is None and 'private' not in repr(result)
    asyncio.run(run())


@pytest.mark.parametrize('adapter', ['openaiCompatible', 'anthropicNative'])
def test_visual_deadline_retains_actual_response_when_transport_cleanup_fails(adapter):
    async def run():
        class Bytes(httpx.AsyncByteStream):
            async def __aiter__(self):
                text = '{"action":"GUIDE","hint":"Retired visual guidance."}'
                event = ({'choices': [{'delta': {'content': text}}]} if adapter == 'openaiCompatible'
                    else {'type': 'content_block_delta', 'delta': {'type': 'text_delta', 'text': text}})
                yield ('data: ' + json.dumps(event) + '\n\n').encode()
                await asyncio.Event().wait()

            async def aclose(self):
                raise RuntimeError('private failed response cleanup')

        response = httpx.Response(200, headers={'content-type': 'text/event-stream'}, stream=Bytes())
        document = config(adapter, profile={'flags': {'supportsJsonMode': True}})
        document['profiles']['voice'] = {'adapter': 'fishAudio', 'baseUrl': 'wss://voice.test/v1/tts'}
        document['slots']['tts'] = {'profile': 'voice', 'model': 's2-pro'}
        selected = Command('reflection', 'reflection', 1, {'reason': 'reflection', 'request': '',
            'history': [{'role': 'user', 'content': 'Question'}, {'role': 'assistant', 'content': 'Answer'}],
            'vision': {'requested': False, 'sources': [{'source': 'screen', 'status': 'current',
                'description': 'Private visual fixture.'}]}, 'visionDeadline': time.monotonic() + .05,
            'topics': [], 'guidance': {'hint': '', 'plan': []}, 'quietSeconds': 0})
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _: response)) as client:
            registry = ProviderRegistry(document, None, client=client)
            result = await decide(selected, lambda: registry)
            assert result.state == 'failed' and result.code == 'CLEANUP'
            assert any(owner is response for owner in result.retained_owners)
            assert result.decision is None and 'private' not in repr(result)
    asyncio.run(run())
