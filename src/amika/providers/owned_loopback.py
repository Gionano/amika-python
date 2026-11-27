"""HTTP connections checked against a retained native loopback service."""

import asyncio

import httpcore
import httpx

from .errors import ProviderCleanupError, ProviderError


class _OwnedLoopbackBackend(httpcore.AnyIOBackend):
    def __init__(self, service, port):
        self.service, self.port = service, port

    async def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):
        if host != '127.0.0.1' or port != self.port or not self.service.running:
            raise ProviderError('NETWORK')
        stream = await super().connect_tcp(host, port, timeout, local_address, socket_options)
        try:
            sock = stream.get_extra_info('socket')
            if sock is None or not await asyncio.to_thread(self.service.process.owns_tcp_peer,
                                                          sock.getsockname(), sock.getpeername()):
                raise ProviderError('NETWORK')
        except BaseException:
            try:
                await stream.aclose()
            except BaseException:
                raise ProviderCleanupError(stream) from None
            raise
        return stream


class _ResponseStream(httpx.AsyncByteStream):
    def __init__(self, stream):
        self.stream = stream

    async def __aiter__(self):
        try:
            async for chunk in self.stream:
                yield chunk
        except httpcore.TimeoutException:
            raise ProviderError('TIMEOUT') from None
        except (httpcore.NetworkError, httpcore.ProtocolError):
            raise ProviderError('NETWORK') from None

    async def aclose(self):
        await self.stream.aclose()


class OwnedLoopbackTransport(httpx.AsyncBaseTransport):
    def __init__(self, service, port):
        self.service, self.port = service, port
        self.pool = httpcore.AsyncConnectionPool(max_connections=16, max_keepalive_connections=0,
            retries=0, network_backend=_OwnedLoopbackBackend(service, port))

    async def handle_async_request(self, request):
        url = request.url
        if (url.scheme != 'http' or url.host != '127.0.0.1' or (url.port or 80) != self.port
                or not self.service.running):
            raise ProviderError('NETWORK')
        try:
            response = await self.pool.handle_async_request(httpcore.Request(
                method=request.method, url=httpcore.URL(scheme=url.raw_scheme, host=url.raw_host,
                    port=self.port, target=url.raw_path), headers=request.headers.raw,
                content=request.stream, extensions=request.extensions))
        except httpcore.TimeoutException:
            raise ProviderError('TIMEOUT') from None
        except (httpcore.NetworkError, httpcore.ProtocolError):
            raise ProviderError('NETWORK') from None
        return httpx.Response(response.status, headers=response.headers,
                              stream=_ResponseStream(response.stream))

    async def aclose(self):
        await self.pool.aclose()
