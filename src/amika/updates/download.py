"""Bounded HTTPS metadata and resumable full-installer transfer on the updater loop."""

import asyncio
import os
import time

import httpx

from .manifest import MAX_MANIFEST, UpdateError, authenticate, channel_url
from .store import pinned_file
from .verify import verify_or_discard


def client(transport=None):
    return httpx.AsyncClient(transport=transport, trust_env=False, follow_redirects=False,
                             headers={'Accept-Encoding': 'identity'},
                             timeout=httpx.Timeout(20, connect=10))


def _headers(response, limit):
    if response.headers.get('content-encoding', 'identity').lower() != 'identity':
        raise UpdateError('network')
    length = response.headers.get('content-length')
    if length is not None and (len(length) > 12 or not length.isascii()
                               or not length.isdecimal() or int(length) > limit):
        raise UpdateError('length')
    return int(length) if length is not None else None


async def _bounded(http, url, limit):
    async with http.stream('GET', url, headers={'Cache-Control': 'no-cache'}) as response:
        if response.status_code != 200:
            raise UpdateError('network')
        _headers(response, limit)
        data = bytearray()
        async for chunk in response.aiter_bytes():
            if len(chunk) > limit - len(data):
                raise UpdateError('length')
            data.extend(chunk)
        return bytes(data)


async def check(http, channel, current):
    async with asyncio.timeout(40):
        url = channel_url(channel) + 'latest.json'
        raw = await _bounded(http, url, MAX_MANIFEST)
        signature = await _bounded(http, url + '.sig', 64)
        return authenticate(raw, signature, channel, current), raw, signature


async def download(http, store, release, progress, *, install_dir=None, clock=time.monotonic):
    """The signed digest binds the complete object, even when a server ignores Range."""
    partial = store.payload(release, partial=True)
    final = store.payload(release)
    if final.exists():
        progress('verifying', release.size, 0)
        verify_or_discard(store, release)
        return
    size = release.size
    offset = partial.stat().st_size if partial.exists() else 0
    if offset > size:
        store.discard(release)
        raise UpdateError('integrity')
    store.require_space(release, remaining=size - offset, install_dir=install_dir)
    progress('downloading', offset, 0)
    if offset < size:
        headers = {'Range': f'bytes={offset}-{size - 1}'} if offset else {}
        async with asyncio.timeout(max(300, size / 32768)):
            async with http.stream('GET', release.url, headers=headers) as response:
                if response.status_code == 206 and offset:
                    expected = f'bytes {offset}-{size - 1}/{size}'
                    if response.headers.get('content-range') != expected:
                        raise UpdateError('range')
                elif response.status_code == 200 and 'content-range' not in response.headers:
                    # A non-ranging mirror is safe only when replacing the prefix from zero.
                    offset = 0
                else:
                    raise UpdateError('network')
                length = _headers(response, size - offset)
                if length is not None and length != size - offset:
                    raise UpdateError('length')
                received = offset
                started = last = clock()
                with pinned_file(partial, write=True, create=not partial.exists()) as stream:
                    if offset and os.fstat(stream.fileno()).st_size != offset:
                        raise UpdateError('range')
                    stream.seek(offset)
                    async for chunk in response.aiter_bytes(128 * 1024):
                        if len(chunk) > size - received:
                            raise UpdateError('length')
                        if received == 0:
                            stream.truncate(0)
                        stream.write(chunk)
                        received += len(chunk)
                        now = clock()
                        if now - last >= .15 or received == size:
                            progress('downloading', received,
                                     int((received - offset) / max(.001, now - started)))
                            last = now
                        await asyncio.sleep(0)
                    stream.flush()
                    os.fsync(stream.fileno())
                if received != size:
                    raise UpdateError('incomplete')
    progress('verifying', size, 0)
    await asyncio.sleep(0)
    verify_or_discard(store, release, partial=True)
