"""Exercise a staged prototype with the application downloader. No network or installation."""

import argparse
import asyncio
import json
from pathlib import Path
import sys
import tempfile

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'src'), str(ROOT)]

from amika import __version__  # noqa: E402
from amika.updates import download, helper  # noqa: E402
from amika.updates.manifest import MAX_MANIFEST, UpdateError, channel_url  # noqa: E402
from amika.updates.service import Approval, Session  # noqa: E402
from amika.updates.store import UpdateStore, pinned_file  # noqa: E402
from scripts.prepare_update import verify  # noqa: E402

BLOCK = 128 * 1024


def require(condition, step):
    if not condition:
        raise RuntimeError(f'Update rehearsal failed at {step}.')


class FileStream(httpx.AsyncByteStream):
    def __init__(self, path, offset):
        self.path, self.offset = path, offset

    async def __aiter__(self):
        with pinned_file(self.path) as stream:
            stream.seek(self.offset)
            while chunk := stream.read(BLOCK):
                yield chunk
                if not self.offset:
                    raise httpx.ReadError('Simulated interruption')


class ReviewOnly:
    """Exercise the real request validator without a process link or a commit method."""

    def __init__(self, store):
        self.store, self.directory = store, store.root.parent
        self.request = None

    async def prepare(self, digest):
        self.request = helper.validate_request(self.store, 'prototype', digest)

    def abort(self):
        self.request = None


async def rehearse(folder, profile):
    release = verify(folder)
    require(release.size > BLOCK, 'fixture size')
    profile.mkdir()
    store = UpdateStore(profile)
    link = ReviewOnly(store)
    url = channel_url('prototype') + 'latest.json'
    requests = []

    def respond(request):
        address = str(request.url)
        requests.append(address)
        if address in (url, url + '.sig'):
            name = 'latest.json' if address == url else 'latest.json.sig'
            with pinned_file(folder / name) as stream:
                return httpx.Response(200, content=stream.read(MAX_MANIFEST + 1))
        require(address == release.url, 'installer origin')
        offset = BLOCK if 'range' in request.headers else 0
        headers = {'Content-Length': str(release.size - offset)}
        if offset:
            span = f'{offset}-{release.size - 1}'
            require(request.headers['range'] == 'bytes=' + span, 'range request')
            headers['Content-Range'] = f'bytes {span}/{release.size}'
        stream = FileStream(folder / release.version / 'AmikaSetup.exe', offset)
        return httpx.Response(206 if offset else 200, headers=headers, stream=stream)

    with store.owner():
        async with download.client(httpx.MockTransport(respond)) as http:
            first = Session(store, 'prototype', http, lambda view: None, link)
            first.restore()
            await first.command('check', True)
            await first.operation
            require(first.view.state == 'available' and first.view.release == release, 'offer')
            await first.command('download', release)
            await first.operation
            require(first.view.state == 'failed' and first.view.error == 'network', 'interruption')
            await first.command('shutdown')

    with store.owner():
        async with download.client(httpx.MockTransport(respond)) as http:
            second = Session(store, 'prototype', http, lambda view: None, link)
            second.restore()
            require(second.view.state == 'paused' and second.view.received == BLOCK, 'restore')
            await second.command('resume', release)
            await second.operation
            require(second.view.state == 'ready', 'installer verification')
            require(requests == [url, url + '.sig', release.url, release.url], 'request order')
            await second.command('install', Approval(release, 'id'))
            await second.operation
            require(second.view.state == 'restarting' and link.request == helper.Request(release, 'id'),
                    'restart preparation')
            await second.command('abort')
            require(second.view.state == 'ready' and link.request is None
                    and store.record('request.json') is None, 'abort')
            await second.command('shutdown')
            store.discard(release)
    return dict(current=__version__, version=release.version, sizeBytes=release.size,
                sha256=release.sha256, resumed_at=BLOCK, handoff_validated=True,
                aborted=True, installer_started=False, network_used=False)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, required=True, help='Local root used by prepare_update.py')
    args = parser.parse_args()
    root = args.root.absolute()
    if root.resolve() != root or not root.is_relative_to(ROOT / '.local'):
        parser.error('Select a staged release under the repository .local directory.')
    try:
        with tempfile.TemporaryDirectory(prefix='update-probe-', dir=ROOT / '.local') as temp:
            result = asyncio.run(rehearse(root / 'updates/prototype', Path(temp) / 'profile'))
    except (OSError, ValueError, UpdateError, RuntimeError) as exc:
        raise SystemExit(f'Could not verify the local update ({type(exc).__name__}).') from None
    print(json.dumps(result))


if __name__ == '__main__':
    main()
