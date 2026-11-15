"""Immutable local embedding identity and actual response cleanup ownership."""

import asyncio
import json

import httpx
import pytest

from amika.providers import ProviderRegistry, ProviderError
from amika.providers.errors import ProviderCleanupError
from test_providers import Chunks, Secrets, config


REVISION = 'a' * 40


def health(revision=REVISION):
    return {'ok': True, 'model': 'BAAI/bge-m3', 'tag': 'bge-m3-d768',
            'dims': 768, 'device': 'cpu', 'revision': revision}


def test_identity_requires_revision_and_excludes_credentials():
    async def check():
        identities = []
        for secret in ('private-first', 'private-second'):
            client = httpx.AsyncClient(transport=httpx.MockTransport(
                lambda request: httpx.Response(200, json=health())))
            registry = ProviderRegistry(config('localEmbedding', model='bge-m3-d768',
                slot='memoryEmbedding'), Secrets({'apiKey': secret}), client=client)
            try:
                identity = await registry.get('memoryEmbedding').embedding_identity()
                assert set(identity) == {'model', 'dimension', 'embeddingRevision', 'providerFingerprint'}
                assert identity['dimension'] == 768 and identity['embeddingRevision'] == REVISION
                assert len(identity['providerFingerprint']) == 64 and secret not in str(identity)
                identities.append(identity)
            finally:
                await registry.aclose()
                await client.aclose()
        assert identities[0] == identities[1]
    asyncio.run(check())


@pytest.mark.parametrize('revision', [None, 'main', 'b' * 39])
def test_unpinned_identity_never_enters_memory(revision):
    async def check():
        client = httpx.AsyncClient(transport=httpx.MockTransport(
            lambda request: httpx.Response(200, json=health(revision))))
        registry = ProviderRegistry(config('localEmbedding', model='bge-m3-d768',
            slot='memoryEmbedding'), Secrets(), client=client)
        try:
            with pytest.raises(ProviderError) as error:
                await registry.get('memoryEmbedding').embedding_identity()
            assert error.value.code == 'BAD_RESPONSE'
        finally:
            await registry.aclose()
            await client.aclose()
    asyncio.run(check())


@pytest.mark.parametrize('operation', ['embed', 'embedding_identity'])
def test_failed_response_close_retains_the_actual_owner(operation):
    async def check():
        class FailedClose(Chunks):
            async def aclose(self):
                self.closed = True
                raise RuntimeError('private-response-detail')

        document = (health() if operation == 'embedding_identity' else
            {'model': 'bge-m3-d768', 'dims': 768, 'revision': REVISION,
             'embeddings': [[1.] + [0.] * 767]})
        stream = FailedClose(json.dumps(document).encode())
        response = httpx.Response(200, stream=stream)
        client = httpx.AsyncClient(transport=httpx.MockTransport(lambda request: response))
        registry = ProviderRegistry(config('localEmbedding', model='bge-m3-d768',
            slot='memoryEmbedding'), Secrets(), client=client)
        try:
            provider = registry.get('memoryEmbedding')
            with pytest.raises(ProviderCleanupError) as error:
                if operation == 'embed':
                    await provider.embed({'texts': ['A public fixture query.'], 'taskType': 'query'})
                else:
                    await provider.embedding_identity()
            assert error.value.owner is response and stream.closed
            assert 'private-response-detail' not in str(error.value)
        finally:
            await registry.aclose()
            await client.aclose()
    asyncio.run(check())
