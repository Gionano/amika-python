"""The updater may outlive Amika only to complete a verified, explicit handoff."""

import asyncio
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import pytest

from amika import __main__ as main, __version__
from amika.updates import helper, launcher, manifest, windows
from amika.updates.manifest import UpdateError
from amika.updates.store import UpdateStore
from amika.updates.verify import verified_installer
from scripts.update_signing import sign
from update_versions import NEXT as TARGET

DATA = b'fixture installer'


@pytest.fixture
def request_store(tmp_path, monkeypatch):
    store = UpdateStore(tmp_path / 'user-data')
    raw = json.dumps(dict(schemaVersion=1, version=TARGET, channel='prototype', platform='windows-x64',
                          installer=f'{TARGET}/AmikaSetup.exe', sizeBytes=len(DATA),
                          publishedAt='2026-12-28T00:00:00Z', sha256=hashlib.sha256(DATA).hexdigest(),
                          changelog={'en': ['Update'], 'id': ['Baru']})).encode()
    public, sig = sign(os.urandom(32), raw)
    monkeypatch.setitem(manifest.PUBLIC_KEYS, 'prototype', public)
    store.remember(raw, sig)
    offer = store.offer('prototype', __version__)
    store.payload(offer).write_bytes(DATA)
    store.request(offer, 'requested', 'id')
    app = tmp_path / 'install' / 'Amika.exe'
    app.parent.mkdir()
    app.write_bytes(b'fixture')
    monkeypatch.setattr(windows, 'registered', lambda channel, version: app)
    monkeypatch.setattr(windows, 'wait_for_launcher', lambda channel: None)
    return store, offer, app


def _run(fixture, monkeypatch, lines, *, clean=True, setup=0, running=True):
    store, offer, app = fixture
    out, events = io.BytesIO(), []

    def spawn(command):
        events.append(command)
        if command[0] == app:
            store.write('ready.json', {'pid': 1234, 'version': offer.version})
            return SimpleNamespace(pid=1234, poll=lambda: None if running else 1)
        return SimpleNamespace(wait=lambda timeout: setup)

    monkeypatch.setattr(windows, 'spawn', spawn)
    commands = lines.replace('DIGEST', offer.sha256).encode()
    rc = helper.supervise(store, 'prototype', app, lambda: clean, io.BytesIO(commands),
                          out, notify=lambda *args: events.append(args))
    return rc, out.getvalue(), events


@pytest.mark.parametrize('commands,code', [
    ('', 0), ('prepare DIGEST\n', 0), ('commit\n', 1),
    ('prepare DIGEST\nabort\ncommit\n', 1), ('prepare other.exe\n', 1),
    ('prepare DIGEST\nprepare DIGEST\ncommit\n', 1),
    ('prepare ' + 'a' * 64 + '\ncommit\n', 1),
])
def test_never_install_on_eof_replay_or_unconfirmed(request_store, monkeypatch, commands, code):
    rc, _, events = _run(request_store, monkeypatch, commands)
    assert rc == code and not events


def test_single_core_only_install_and_clean_relaunch(request_store, monkeypatch):
    store, offer, app = request_store
    protected = {}
    for name in ('settings.json', 'memory/index.json', 'engines/installed.json',
                 'models/placeholder.txt', 'pending-installer-components.json'):
        path = store.root.parent / name
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(b'keep')
        protected[path] = path.read_bytes()
    rc, output, events = _run(request_store, monkeypatch, 'prepare DIGEST\ncommit\ncommit\n')
    assert rc == 0 and output == b'prepared\n'
    install, restart = events
    assert install[0] == store.payload(offer)
    assert {'/VERYSILENT', '/NORESTART', '/NOCLOSEAPPLICATIONS', '/SUPPRESSMSGBOXES',
            '/COMPONENTS=core', '/AMIKAUPDATE=1'}.issubset(install)
    assert restart == [app, '--after-update']
    assert all(path.read_bytes() == content for path, content in protected.items())
    assert store.record('request.json')['phase'] == 'installing'
    assert not _run(request_store, monkeypatch, 'prepare DIGEST\ncommit\n')[2]


@pytest.mark.parametrize('failure', ['unclean', 'busy', 'installer', 'launch', 'integrity', 'registration'])
def test_helper_recovery(request_store, monkeypatch, failure):
    store, offer, app = request_store
    if failure == 'integrity':
        store.payload(offer).write_bytes(b'altered')
    if failure == 'busy':
        def timeout(channel):
            raise UpdateError('busy')
        monkeypatch.setattr(windows, 'wait_for_launcher', timeout)
    if failure == 'registration':
        monkeypatch.setattr(windows, 'registered', lambda *args: app.with_name('changed.exe'))
    rc, _, events = _run(request_store, monkeypatch, 'prepare DIGEST\ncommit\n',
                         clean=failure != 'unclean', setup=int(failure == 'installer'),
                         running=failure != 'launch')
    assert rc == 1 and events[-1][1] == 'id'
    assert store.record('request.json')['phase'] == 'failed'
    if failure not in ('installer', 'launch'):
        assert len(events) == 1
    if failure == 'integrity':
        assert not store.payload(offer).exists()


def test_ready_requires_new_launch_and_timeout(request_store):
    store, release, _ = request_store
    store.write('ready.json', {'pid': 7, 'version': '0.1.22'})
    process = SimpleNamespace(pid=7, poll=lambda: None)
    with pytest.raises(UpdateError, match='launch'):
        helper.wait_for_ready(store, process, release.version, timeout=.005)


def test_helper_pin_and_stable_authenticode_gate(request_store, monkeypatch):
    store, release, app = request_store
    digest = hashlib.sha256(app.read_bytes()).hexdigest()
    staged = launcher.stage_helper(store, app, digest)
    assert staged.parent == store.root and staged.read_bytes() == app.read_bytes()
    with pytest.raises(UpdateError, match='handoff'):
        launcher.stage_helper(store, app, '0' * 64)
    from dataclasses import replace
    stable = replace(release, channel='stable')
    with pytest.raises(UpdateError, match='publisher'), verified_installer(store.payload(release), stable):
        pass


def test_application_gates_and_inno_contract(monkeypatch):
    monkeypatch.setattr(sys, 'platform', 'win32')
    monkeypatch.setattr(sys, 'frozen', False, raising=False)
    assert main._update_channel((), True) is None
    monkeypatch.setattr(sys, 'frozen', True)
    for mode in ('--component-setup-only', '--install-components', '--doctor', '--settings-probe',
                 '--smoke-test', '--chat', '--data-dir'):
        assert main._update_channel((mode,), True) is None
    for mode in ((), ('--after-update',), ('--after-component-setup',)):
        assert main._update_channel(mode, True) == 'prototype'
        assert main._update_channel(mode, False) == 'stable'
    source = (Path(__file__).resolve().parents[1] / 'packaging/amika.iss').read_text('utf-8')
    for channel in windows.APP_IDS:
        assert windows.APP_IDS[channel] in source and windows.MUTEX[channel] in source
    assert "'InstallLocation'" in source and 'wpSelectComponents' in source
    assert "WizardSelectComponents('core')" in source and "'--after-update'" in source
    assert "Result := not Upgrading and" in source and '{param:AMIKAUPDATE|0}' in source
    decision = source.split('function InitializeSetup: Boolean;', 1)[-1].split('end;', 1)[0]
    assert 'Upgrading := RegisteredInstall;' in decision
    components = source.split('[Components]')[1].split('[Files]')[0].strip().splitlines()
    assert 'Check:' not in components[0] and 'Name: "core"' in components[0]
    assert all('Check: FreshInstall' in line for line in components[1:])


@pytest.mark.skipif(os.name != 'nt', reason='Windows Job Object integration')
def test_pre_job_supervisor_survives_while_worker_lifetime_remains_enabled(tmp_path):
    # The pre-job child checks the PID from both inherited pipes, waits for the REAL owner
    # handle and writes a marker only after the protected owner has exited cleanly.
    base_exe = Path(sys.base_prefix) / 'python.exe'
    src = Path(__file__).resolve().parents[1] / 'src'
    child = """
from pathlib import Path
import sys
sys.stderr = sys.stdout
from amika.updates.windows import owning_process
with owning_process(Path(sys.executable).resolve(strict=True)) as exited:
    print('ready', flush=True)
    if sys.stdin.buffer.readline() == b'commit\\n' and exited():
        Path(sys.argv[1]).write_text('confirmed')
"""
    owner = """
import sys
from pathlib import Path
from amika.core.process_lifetime import ensure_process_lifetime
from amika.updates.windows import spawn
child = spawn([Path(sys.executable), '-B', '-c', sys.argv[1], sys.argv[2]], pipes=True)
assert ensure_process_lifetime().protected
response = child.stdout.readline().strip()
assert response == b'ready', (response, child.stdout.read())
child.stdin.write(b'commit\\n')
child.stdin.close()
"""
    marker = tmp_path / 'supervised.txt'
    result = subprocess.run([str(base_exe), '-B', '-c', owner, child, str(marker)],
                            env=dict(os.environ, PYTHONPATH=str(src), TEMP=str(tmp_path), TMP=str(tmp_path)),
                            cwd=tmp_path, timeout=20, capture_output=True)
    assert result.returncode == 0, result.stderr
    import time
    end = time.monotonic() + 10
    while not marker.exists() and time.monotonic() < end:
        time.sleep(.05)
    assert marker.read_text() == 'confirmed'


def test_link_only_commits_after_acknowledgment(tmp_path):
    class Incoming(io.BytesIO):
        def close(self):
            pass

    pipe = Incoming()
    fake = SimpleNamespace(stdin=pipe, stdout=io.BytesIO(b'prepared\n'))
    link = launcher.HelperLink(fake, tmp_path)
    asyncio.run(link.prepare('1' * 64))
    assert link.finish(True) and pipe.getvalue().endswith(b'\ncommit\n')
    assert not link.finish(True)
