"""Embedding requests on TCP connections owned by the admitted BGE process."""

from urllib.parse import urlsplit

import httpx

from amika.providers.adapters import LocalEmbedding
from amika.providers.errors import ProviderError
from amika.providers.owned_loopback import OwnedLoopbackTransport as _OwnedLoopbackTransport
from amika.providers.transport import HttpTransport
from amika.setup.engine_bge_launch import ManagedBgeService, _hex


class ManagedLocalEmbedding(LocalEmbedding):
    """An in-memory provider whose fingerprint stays stable across port changes."""

    def __init__(self, service):
        if (type(service) is not ManagedBgeService or not _hex(service.embedding_fingerprint, 64)
                or not _hex(service.revision, 40) or service.device not in ('cpu', 'cuda')):
            raise ProviderError('BAD_REQUEST')
        try:
            url = urlsplit(service.base_url)
            port = url.port
        except ValueError:
            raise ProviderError('BAD_REQUEST') from None
        if url.scheme != 'http' or not port or service.base_url != f'http://127.0.0.1:{port}':
            raise ProviderError('BAD_REQUEST')
        self.service = service
        self.client = httpx.AsyncClient(transport=_OwnedLoopbackTransport(service, port),
                                       trust_env=False, follow_redirects=False, timeout=None)
        super().__init__({'baseUrl': service.base_url}, 'bge-m3-d768', {}, {}, {},
                         {'embeddings': True}, HttpTransport(self.client))

    async def embedding_identity(self, request=None):
        status = await self.health(request)
        if status['revision'] != self.service.revision or status['device'] != self.service.device:
            raise ProviderError('BAD_RESPONSE')
        return {'model': self.model, 'dimension': 768, 'embeddingRevision': self.service.revision,
                'providerFingerprint': self.service.embedding_fingerprint}

    async def embed(self, request):
        result = await super().embed(request)
        if result.get('revision') != self.service.revision:
            raise ProviderError('BAD_RESPONSE')
        return result

    async def aclose(self):
        await self.client.aclose()
