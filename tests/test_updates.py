"""No public network, installed application or release identity is used here."""

import asyncio
from dataclasses import replace
import hashlib
import json
import os
import time

import httpx
import pytest

from amika import __version__ as CURRENT
from amika.updates import download, manifest
from amika.updates.manifest import UpdateError, authenticate
from amika.updates.service import CHECK_INTERVAL, Session, UpdateWorker
from amika.updates.signature import verified
from amika.updates.store import Preferences, UpdateStore
from scripts.update_signing import initialize, prototype_signature, sign
from update_versions import NEXT as VERSION, next_patch

DATA = b'MZ' + bytes(range(256)) * 1500
BASE = 'https://buckets.amika-is.me/updates/prototype/'


def artifact(**values):
    return dict({'schemaVersion': 1, 'channel': 'prototype', 'version': VERSION,
                 'publishedAt': '2026-12-29T01:02:03Z', 'platform': 'windows-x64',
                 'sizeBytes': len(DATA), 'sha256': hashlib.sha256(DATA).hexdigest(),
                 'installer': VERSION + '/AmikaSetup.exe',
                 'changelog': {'en': ['New version'], 'id': ['Versi baru']}}, **values)


@pytest.fixture
def signed(monkeypatch):
    seed = os.urandom(32)

    def issue(value=None):
        raw = artifact() if value is None else value
        if not isinstance(raw, bytes):
            raw = json.dumps(raw).encode()
        public, sig = sign(seed, raw)
        monkeypatch.setitem(manifest.PUBLIC_KEYS, 'prototype', public)
        return raw, sig

    return issue


def release(signed):
    return authenticate(*signed(), 'prototype', CURRENT)


def test_rfc8032_public_verification_vector():
    # RFC 8032 section 7.1, empty message. Public verification material only.
    public = bytes.fromhex('d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a')
    signature = bytes.fromhex('e5564300c360ac729086e2cc806e828a84877f1eb8e5d974d873e06522490155'
                              '5fb8821590a33bacc61e39701cf9b46bd25bf5f0595bbe24655141438e7a100b')
    assert verified(public, b'', signature)
    assert not verified(public, b'1', signature)


@pytest.mark.skipif(os.name != 'nt', reason='Windows DPAPI')
def test_dedicated_signing_identity_cannot_be_overwritten(tmp_path):
    location = tmp_path / 'fixture.dpapi'
    public = initialize(location)
    assert verified(public, DATA, prototype_signature(DATA, identity=location)[1])
    with pytest.raises(FileExistsError):
        initialize(location)


def test_newer_equal_older(signed):
    body, sig = signed()
    assert authenticate(body, sig, 'prototype', '0.1.9').url == BASE + VERSION + '/AmikaSetup.exe'
    assert authenticate(body, sig, 'prototype', VERSION) is None
    with pytest.raises(UpdateError, match='downgrade'):
        authenticate(body, sig, 'prototype', next_patch(VERSION))
    for raw, signature in [(body + b' ', sig), (body, sig[:-1]), (b'{', b'!')]:
        with pytest.raises(UpdateError, match='signature'):
            authenticate(raw, signature, 'prototype', CURRENT)


@pytest.mark.parametrize('change', [
    {'channel': 'stable'}, {'schemaVersion': True}, {'version': '0.1.024'}, {'version': 'v1'},
    {'sizeBytes': True}, {'sizeBytes': -1}, {'sizeBytes': 10**10}, {'sha256': '0' * 63},
    {'platform': 'linux-x64'}, {'publishedAt': '2026-02-30T00:00:00Z'},
    {'changelog': {'en': ['title']}}, {'changelog': {'en': ['bad\nline'], 'id': ['a']}},
    {'installer': '../AmikaSetup.exe'}, {'installer': 'https://example.invalid/app.exe'},
    {'installer': VERSION + '/AmikaSetup.exe?download'}, {'other': True},
])
def test_reject_incompatible_signed_documents(signed, change):
    with pytest.raises(UpdateError, match='manifest'):
        authenticate(*signed(artifact(**change)), 'prototype', CURRENT)


def test_duplicate_keys_rejected(signed):
    raw = b'{"version":"' + VERSION.encode() + b'",' + json.dumps(artifact()).encode()[1:]
    with pytest.raises(UpdateError, match='manifest'):
        authenticate(*signed(raw), 'prototype', CURRENT)


@pytest.mark.parametrize('response', ['resume', 'ignore', 'corrupt', 'mismatch', 'redirect', 'truncated'])
def test_range_and_recovery(tmp_path, signed, response):
    offer = release(signed)
    store = UpdateStore(tmp_path)
    partial = store.payload(offer, partial=True)
    partial.write_bytes(DATA[:2000])
    progress = []

    def handler(request):
        assert str(request.url) == offer.url and request.headers['range'] == f'bytes=2000-{len(DATA)-1}'
        assert request.headers['accept-encoding'] == 'identity'
        if response == 'redirect':
            return httpx.Response(302, headers={'Location': 'https://example.invalid/elsewhere'})
        if response == 'ignore':
            return httpx.Response(200, content=DATA)
        remaining = DATA[2000:]
        if response == 'corrupt':
            remaining = b'x' * len(remaining)
        if response == 'truncated':
            remaining = remaining[:500]
        start = 1000 if response == 'mismatch' else 2000
        return httpx.Response(206, content=remaining,
                              headers={'Content-Range': f'bytes {start}-{len(DATA)-1}/{len(DATA)}'})

    async def run():
        async with download.client(httpx.MockTransport(handler)) as http:
            await download.download(http, store, offer, lambda *event: progress.append(event))

    if response in ('ignore', 'resume'):
        asyncio.run(run())
        assert store.payload(offer).read_bytes() == DATA
        assert progress[-1] == ('verifying', len(DATA), 0)
        assert not partial.exists()
    else:
        with pytest.raises(UpdateError):
            asyncio.run(run())
        assert not store.payload(offer).exists()
        assert not partial.exists() if response == 'corrupt' else partial.read_bytes() == DATA[:2000]


def test_safe_paths_lock_and_space(tmp_path, signed, monkeypatch):
    store = UpdateStore(tmp_path)
    offer = release(signed)
    with store.owner():
        with pytest.raises(UpdateError, match='busy'), store.owner():
            pass
    with store.owner():
        pass
    with pytest.raises(UpdateError, match='path'):
        store.file('../outside')
    target = tmp_path / 'data.txt'
    target.write_text('original')
    os.link(target, store.payload(offer, partial=True))
    with pytest.raises(UpdateError, match='path'):
        store.payload(offer, partial=True)
    assert target.read_text() == 'original'
    monkeypatch.setattr('shutil.disk_usage', lambda path: type('Disk', (), dict(free=1)))
    with pytest.raises(UpdateError) as error:
        store.require_space(offer, remaining=offer.size, install_dir=tmp_path)
    assert error.value.required > offer.size


def test_stream_timeout_resume_cancel_and_schedule(tmp_path, signed):
    raw, signature = signed()
    calls = []
    now = [0]
    streamed = asyncio.Event()

    class Slow(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield DATA[:131072]
            streamed.set()
            await asyncio.sleep(60)

    def handler(request):
        url = str(request.url)
        calls.append(url)
        if url == BASE + 'latest.json':
            return httpx.Response(200, content=raw)
        if url == BASE + 'latest.json.sig':
            return httpx.Response(200, content=signature)
        if 'range' not in request.headers:
            return httpx.Response(200, stream=Slow())
        assert request.headers['range'].startswith('bytes=131072-')
        return httpx.Response(206, content=DATA[131072:],
                              headers={'Content-Range': f'bytes 131072-{len(DATA)-1}/{len(DATA)}'})

    async def run():
        store = UpdateStore(tmp_path)
        snapshots = []
        async with download.client(httpx.MockTransport(handler)) as http:
            def session():
                s = Session(store, 'prototype', http, snapshots.append, current=CURRENT,
                            monotonic=lambda: now[0], clock=lambda: now[0])
                s.restore()
                return s
            app = session()
            now[0] = 29
            await app.tick()
            assert not calls
            now[0] = 30
            await app.tick()
            await app.operation
            assert app.view.state == 'available' and app.view.notice == 1
            await app.command('later')
            assert store.preferences().muted(VERSION, 31)
            assert not store.preferences().muted(next_patch(VERSION), 31)
            assert not store.preferences().muted(VERSION, 86430)
            now[0] += CHECK_INTERVAL - 1
            await app.tick()
            assert len(calls) == 2
            now[0] += 1
            await app.tick()
            await app.operation
            assert len(calls) == 4 and app.view.notice == 1
            await app.command('auto_check', False)
            await app.command('auto_download', True)
            now[0] += 100000
            await app.tick()
            assert len(calls) == 4
            await app.command('check', True)
            await asyncio.wait_for(streamed.wait(), 3)
            await app.command('pause')
            assert app.view.state == 'paused' and app.view.received == 131072
            app = session()
            assert app.view.state == 'paused' and app.view.prefs.auto_download
            await app.command('cancel')
            assert app.view.state == 'available' and not store.payload(app.view.release, partial=True).exists()
            streamed.clear()
            await app.command('download')
            await asyncio.wait_for(streamed.wait(), 3)
            await app.command('shutdown')
            app = session()
            await app.command('resume')
            await app.operation
            assert app.view.state == 'ready' and store.payload(app.view.release).read_bytes() == DATA
            assert session().view.state == 'ready'

    asyncio.run(run())


def test_threaded_worker_cancellation_and_privacy(tmp_path, signed):
    raw, signature = signed()
    observed = []

    def handler(request):
        observed.append(str(request.url))
        return httpx.Response(200, content=signature if str(request.url).endswith('.sig') else raw)

    worker = UpdateWorker(tmp_path, 'prototype', transport=httpx.MockTransport(handler))
    worker.start()
    try:
        worker.send('check', True)
        until = time.monotonic() + 4
        while time.monotonic() < until and worker.snapshot.state in ('loading', 'idle', 'checking'):
            time.sleep(.02)
        assert worker.snapshot.state == 'available'
        worker.send('auto_check', False)
    finally:
        assert worker.shutdown()
    assert observed == [BASE + 'latest.json', BASE + 'latest.json.sig']
    assert worker.store.preferences() == replace(Preferences(), auto_check=False)
    assert {path.name for path in tmp_path.iterdir()} == {'updates'}


@pytest.mark.parametrize('manual', [False, True])
def test_offline_metadata_refresh_keeps_verified_installer_usable(tmp_path, signed, manual):
    store = UpdateStore(tmp_path)
    store.remember(*signed())
    offer = store.offer('prototype', CURRENT)
    store.payload(offer).write_bytes(DATA)
    now = [0]

    def offline(request):
        raise httpx.ConnectError('offline', request=request)

    async def run():
        async with download.client(httpx.MockTransport(offline)) as http:
            app = Session(store, 'prototype', http, lambda view: None,
                          current=CURRENT, monotonic=lambda: now[0])
            app.restore()
            assert app.view.state == 'ready'
            notice = app.view.notice
            if manual:
                await app.command('check', True)
            else:
                now[0] = 30
                await app.tick()
            await app.operation
            assert app.view.state == 'ready' and app.view.release == offer
            assert app.view.error == ('network' if manual else '')
            assert app.view.notice == notice
            assert store.payload(offer).read_bytes() == DATA

    asyncio.run(run())


def test_unreadable_preferences_do_not_enable_network_or_hide_upgrade_receipt(tmp_path, signed):
    store = UpdateStore(tmp_path)
    store.remember(*signed())
    store.request(store.offer('prototype', CURRENT), 'installing')
    store.file('preferences.json').write_bytes(b'{')
    requests = []
    now = [0]

    async def run():
        async with download.client(httpx.MockTransport(requests.append)) as http:
            app = Session(store, 'prototype', http, lambda view: None, current=VERSION,
                          monotonic=lambda: now[0])
            app.restore()
            assert not app.view.prefs.auto_check and app.view.error == 'storage'
            await app.command('gui_ready')
            assert store.record('ready.json') == {'pid': os.getpid(), 'version': VERSION}
            assert store.record('request.json')['phase'] == 'confirmed'
            now[0] = CHECK_INTERVAL * 2
            await app.tick()
            assert not requests and app.operation is None
            await app.command('auto_check', True)
            assert store.preferences().auto_check

    asyncio.run(run())


@pytest.mark.parametrize('phase', ['requested', 'installing', 'failed'])
def test_interrupted_upgrade_retry_revalidates_local_installer_without_restarting(tmp_path, signed, phase):
    store = UpdateStore(tmp_path)
    store.remember(*signed())
    offer = store.offer('prototype', CURRENT)
    store.payload(offer).write_bytes(DATA)
    store.request(offer, phase, 'id')
    requests = []

    async def run():
        async with download.client(httpx.MockTransport(requests.append)) as http:
            app = Session(store, 'prototype', http, lambda view: None, current=CURRENT)
            app.restore()
            assert app.view.error == 'interrupted' and app.view.retry == 'download'
            assert app.view.release == offer and app.view.state == 'failed'
            assert app.operation is None
            await app.command('retry')
            await app.operation
            assert app.view.state == 'ready' and not requests
            assert store.record('request.json') is None

    asyncio.run(run())


def test_stale_actions_cannot_download_or_snooze_a_newer_offer(tmp_path, signed):
    store = UpdateStore(tmp_path)
    store.remember(*signed())
    offer = store.offer('prototype', CURRENT)
    previous = replace(offer, version='0.1.22')

    async def run():
        app = Session(store, 'prototype', None, lambda view: None, current=CURRENT)
        app.restore()
        await app.command('later', previous)
        await app.command('download', previous)
        assert app.operation is None and store.preferences() == Preferences()
        assert app.view.state == 'available'

    asyncio.run(run())
