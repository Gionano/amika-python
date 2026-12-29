"""Stage and read back a signed local release using a disposable test identity."""

import asyncio
from dataclasses import replace
import io
import os
from pathlib import Path

import httpx
import pytest

from amika import __version__
from amika.updates import download, helper, manifest
from amika.updates.manifest import UpdateError
from amika.updates.service import Approval, Session
from amika.updates.store import UpdateStore
from scripts import prepare_update as prepare
from scripts.update_signing import sign
from update_versions import NEXT

NOTES = {'en': ['Test release'], 'id': ['Rilis uji']}


class FakeBucket:
    def __init__(self):
        self.data = {}
        self.arguments = {}
        self.corrupt = False
        self.events = []

    def put_object(self, **options):
        name = options['Key']
        assert options['Bucket'] == 'fixture'
        self.arguments[name] = options
        self.events.append(('put', name))
        self.data[name] = options['Body'].read()

    def get_object(self, **options):
        name = options['Key']
        self.events.append(('verify', name))
        return {'Body': io.BytesIO(self.data[name] + (b'!' if self.corrupt else b''))}


@pytest.fixture
def stage(tmp_path, monkeypatch):
    installer = tmp_path / 'test-setup.exe'
    installer.write_bytes(b'MZ' + b'installer' * 32768)
    seed = os.urandom(32)
    public, _ = sign(seed, b'')
    monkeypatch.setitem(manifest.PUBLIC_KEYS, 'prototype', public)
    monkeypatch.setattr(prepare, 'installer_version', lambda path: NEXT)
    release = prepare.prepare(installer, NOTES, tmp_path, signer=lambda raw: sign(seed, raw))
    assert release.version == NEXT
    return tmp_path / 'updates/prototype'


def test_only_authenticated_immutable_releases(stage, tmp_path):
    assert helper.verify_staged(stage) == NEXT
    with pytest.raises(FileExistsError):
        prepare.prepare(tmp_path / 'test-setup.exe', NOTES, tmp_path)
    with pytest.raises(ValueError, match='signer'):
        prepare.prepare(tmp_path / 'test-setup.exe', NOTES, tmp_path / 'other',
                        signer=lambda raw: sign(os.urandom(32), raw))
    (stage / NEXT / 'AmikaSetup.exe').write_bytes(b'corrupt')
    with pytest.raises(UpdateError, match='integrity'):
        prepare.verify(stage)
    assert helper.main(['--verify-staged', str(stage)]) == 1


def test_staging_rejects_notes_and_signature_mismatch(stage):
    (stage / NEXT / 'changelog.json').write_bytes(b'{}')
    with pytest.raises(ValueError, match='notes'):
        prepare.verify(stage)
    (stage / 'latest.json.sig').write_bytes(b'untrusted')
    with pytest.raises(UpdateError, match='signature'):
        prepare.verify(stage)


def test_offline_rehearsal_resumes_and_aborts_before_install(stage, tmp_path):
    from scripts.probe_update import rehearse

    profile = tmp_path / 'probe'
    result = asyncio.run(rehearse(stage, profile))
    assert result['version'] == NEXT
    assert result['resumed_at'] == 128 * 1024
    assert result['sizeBytes'] == (stage / NEXT / 'AmikaSetup.exe').stat().st_size
    assert result['handoff_validated'] and result['aborted']
    assert not result['installer_started'] and not result['network_used']
    assert not (profile / 'updates/request.json').exists()
    assert not list((profile / 'updates').glob('payload-*'))
    with pytest.raises(FileExistsError):
        asyncio.run(rehearse(stage, profile))


def test_r2_order_caching_and_independent_readback(stage):
    bucket = FakeBucket()
    prepare.publish(stage, prepare.R2Bucket(bucket, 'fixture'))
    names = [f'updates/prototype/{name}' for name in
             [f'{NEXT}/AmikaSetup.exe', f'{NEXT}/changelog.json', 'latest.json.sig', 'latest.json']]
    assert bucket.events == [(operation, name) for name in names for operation in ['put', 'verify']]
    for index, name in enumerate(names):
        assert bucket.arguments[name]['CacheControl'] == (
            prepare.ARTIFACT_CACHE if index < 2 else prepare.METADATA_CACHE)
        assert ('IfNoneMatch' in bucket.arguments[name]) == (index < 2)
    bucket = FakeBucket()
    bucket.corrupt = True
    with pytest.raises(ValueError, match='verification'):
        prepare.publish(stage, prepare.R2Bucket(bucket, 'fixture'))
    assert list(bucket.data) == names[:1]


def test_user_approval_bound_to_artifact_and_reconciled_on_gui_ready(stage, tmp_path):
    store = UpdateStore(tmp_path / 'isolated')

    def handler(request):
        assert request.url.host == 'buckets.amika-is.me'
        return httpx.Response(200, content=(tmp_path / request.url.path.lstrip('/')).read_bytes())

    class Helper:
        directory = tmp_path
        accepted = None

        async def prepare(self, sha):
            self.accepted = helper.validate_request(store, 'prototype', sha)

    async def run():
        link = Helper()
        async with download.client(httpx.MockTransport(handler)) as http:
            app = Session(store, 'prototype', http, lambda view: None, link)
            app.restore()
            await app.command('check', True)
            await app.operation
            release = app.view.release
            await app.command('download')
            await app.operation
            assert app.view.state == 'ready'
            with pytest.raises(UpdateError, match='handoff'):
                await app.command('install', Approval(replace(release, sha256='0' * 64), 'en'))
            assert not link.accepted and store.record('request.json') is None
            await app.command('install', Approval(release, 'id'))
            await app.operation
            assert app.view.state == 'restarting'
            assert link.accepted == helper.Request(release, 'id')
            old = Session(store, 'prototype', http, lambda view: None, link)
            old.restore()
            assert old.view.error == 'interrupted' and old.view.state == 'failed'
            await old.tick()
            assert old.operation is None
            store.request(release, 'installing', 'id')
            new = Session(store, 'prototype', http, lambda view: None, link, current=NEXT)
            new.restore()
            assert store.record('ready.json') is None
            await new.command('gui_ready')
            assert store.record('ready.json') == {'version': NEXT, 'pid': os.getpid()}
            assert store.record('request.json')['phase'] == 'confirmed'
            assert new.view.state == 'confirmed'
            assert not store.payload(release).exists() and store.read('offer.bin') is None

    asyncio.run(run())


def test_source_app_installer_and_package_versions_match():
    import tomllib
    root = Path(__file__).resolve().parents[1]
    assert __version__ == tomllib.loads((root / 'pyproject.toml').read_text())['project']['version']
    assert f'#define AppVersion "{__version__}"' in (root / 'packaging/amika.iss').read_text()


def test_version_only_candidate_uses_isolated_build_inputs(tmp_path):
    import tomllib
    source = tmp_path / 'source'
    prepare.candidate(source, NEXT)
    assert f'__version__ = "{NEXT}"' in (source / 'src/amika/__init__.py').read_text()
    assert f'#define AppVersion "{NEXT}"' in (source / 'packaging/amika.iss').read_text()
    assert tomllib.loads((source / 'pyproject.toml').read_text())['project']['version'] == NEXT
    for name in ('packaging/amika.spec', 'packaging/updater.spec', 'src/amika/updates/helper.py',
                 'packaging/notices/OpenSSL-3-Apache-2.0.txt', 'assets/managed-engines.json'):
        assert (source / name).read_bytes() == (prepare.ROOT / name).read_bytes()
    assert not (source / '.local').exists()
    assert not (source / 'scripts/update_signing.py').exists()
    with pytest.raises(FileExistsError):
        prepare.candidate(source, NEXT)
    with pytest.raises(ValueError):
        prepare.candidate(tmp_path / 'old', __version__)


def test_frozen_comparison_detects_mixed_or_stale_application_modules():
    from scripts.check_bundle import frozen_source_problems

    class Archive:
        toc = {'amika': None, 'amika.updates.helper': None, 'unrelated': None}

        def extract(self, name):
            if name == 'amika':
                return compile(b'__version__ = "0.1.22"', 'amika/__init__.py', 'exec', dont_inherit=True)
            path = prepare.ROOT / 'src/amika/updates/helper.py'
            return compile(path.read_bytes(), 'amika/updates/helper.py', 'exec', dont_inherit=True)

    assert frozen_source_problems(Archive(), 'AmikaUpdater.exe') == [
        'AmikaUpdater.exe differs from source: amika']


def test_settings_to_popup_to_clean_restart_with_real_worker(stage, tmp_path, monkeypatch):
    import time

    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication

    from amika.core.paths import AppPaths
    from amika.ui.setup_window import SetupWindow
    from amika.ui.update_controller import UpdateController, restart_status
    from amika.updates.service import UpdateWorker

    app = QApplication.instance() or QApplication([])
    paths = AppPaths(tmp_path / 'profile').ensure()
    store = UpdateStore(paths.root)
    events = []
    calls = []

    def handler(request):
        assert request.url.host == 'buckets.amika-is.me'
        name = request.url.path.removeprefix('/updates/prototype/')
        assert name in ('latest.json', 'latest.json.sig', NEXT + '/AmikaSetup.exe')
        calls.append(name)
        return httpx.Response(200, content=(stage / name).read_bytes())

    class Link:
        directory = tmp_path

        async def prepare(self, digest):
            events.append(helper.validate_request(store, 'prototype', digest))

        def finish(self, authorized):
            events.append(('finish', authorized))
            return True

    def wait(predicate):
        deadline = time.monotonic() + 12
        while not predicate():
            assert time.monotonic() < deadline, controller.view
            QTest.qWait(10)

    def click(card, name):
        button, = [b for b in card.buttons if b.isVisible() and b.property('command') == name]
        assert button.isEnabled()
        button.click()

    monkeypatch.setattr(QApplication, 'quit', lambda: events.append('quit'))
    owner = SetupWindow(paths)
    worker = UpdateWorker(paths.root, 'prototype', Link(), transport=httpx.MockTransport(handler))
    controller = UpdateController(owner, 'prototype', worker.helper, worker=worker)
    try:
        owner.open_from_launcher()
        wait(lambda: controller._ready and controller.view.state == 'idle')
        assert owner._open_settings()
        editor = owner.settings_window
        wait(lambda: editor.ready and not editor.busy)
        editor.search.setText('pembaruan')
        editor.navigation.open_first()
        assert editor._page == 'updates'
        wait(lambda: restart_status(owner) == 'idle')
        click(editor.info['updates'].card, 'check')
        wait(lambda: controller.popup.isVisible() and controller.view.state == 'available')
        click(controller.popup.card, 'download')
        wait(lambda: controller.view.state == 'ready')
        assert not events and store.record('request.json') is None
        click(controller.popup.card, 'install')
        wait(lambda: owner._closing)
        assert events == [helper.Request(controller.view.release, owner.language), 'quit']
        assert calls == ['latest.json', 'latest.json.sig', NEXT + '/AmikaSetup.exe']
    finally:
        owner.close()
        cleaned = owner.shutdown_avatar_loading(timeout=5)
        stopped = controller.shutdown(cleaned)
        owner.deleteLater()
        app.processEvents()
    assert cleaned and stopped and events[-1] == ('finish', True)
