"""Out-of-job updater. A persisted request by itself never authorizes installation."""

import ctypes
from dataclasses import dataclass
from pathlib import Path
import re
import sys
import time

from amika import __version__
from amika.core.paths import AppPaths
from .manifest import MAX_MANIFEST, Release, UpdateError, authenticate
from .store import UpdateStore, pinned_file
from .verify import verified_installer
from . import windows

INSTALL_FLAGS = ('/VERYSILENT', '/SUPPRESSMSGBOXES', '/NORESTART', '/NOCLOSEAPPLICATIONS',
                 '/NORESTARTAPPLICATIONS', '/SP-', '/TYPE=minimal', '/COMPONENTS=core',
                 '/AMIKAUPDATE=1', '/RESTARTEXITCODE=3010')


@dataclass(frozen=True)
class Request:
    release: Release
    language: str


def validate_request(store, channel, digest, current=__version__):
    request = store.record('request.json')
    release = store.offer(channel, current)
    if (not request or not release or request.get('phase') != 'requested'
            or request.get('language') not in ('en', 'id')
            or request.get('version') != release.version
            or request.get('sha256') != digest or release.sha256 != digest):
        raise UpdateError('handoff')
    return Request(release, request['language'])


def wait_for_ready(store, process, version, timeout=90):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if process.poll() is not None:
            break
        ready = store.record('ready.json')
        if ready == {'pid': process.pid, 'version': version}:
            return
        time.sleep(.25)
    raise UpdateError('launch')


def install(store, channel, app, request, *, current=__version__):
    release = request.release
    windows.wait_for_launcher(channel)
    with store.owner():
        if (windows.registered(channel, current) != app
                or validate_request(store, channel, release.sha256, current) != request):
            raise UpdateError('handoff')
        store.require_space(release, install_dir=app.parent)
        with verified_installer(store.payload(release), release) as installer:
            store.request(release, 'installing', request.language)
            store.file('ready.json').unlink(missing_ok=True)
            setup = windows.spawn([installer, *INSTALL_FLAGS])
            if setup.wait(timeout=900) != 0:
                raise UpdateError('installer')
        if windows.registered(channel, release.version) != app:
            raise UpdateError('registration')
    # The relaunched GUI needs the same owner lock before it can report readiness.
    process = windows.spawn([app, '--after-update'])
    wait_for_ready(store, process, release.version)


def recovery_message(code, language):
    en = language == 'en'
    if code == 'busy':
        return ('Close all Amika windows and retry the update.' if en else
                'Tutup semua jendela Amika lalu coba perbarui lagi.')
    if code == 'launch':
        return ('Amika did not confirm startup. Open it from the Start menu. If it still fails, '
                'run the latest Amika Setup manually to repair the installation.' if en else
                'Amika belum berhasil dibuka. Buka dari menu Start. Jika masih gagal, '
                'jalankan Amika Setup terbaru secara manual untuk memperbaiki instalasi.')
    return ('The update could not finish. Reopen Amika and retry in Settings > Updates, '
            'or run the latest Amika Setup manually. Keep your data folder.' if en else
            'Pembaruan belum selesai. Buka kembali Amika dan coba di Pengaturan > Pembaruan, '
            'atau jalankan Amika Setup terbaru secara manual. Simpan folder data Anda.')


def show_error(code, language):
    ctypes.windll.user32.MessageBoxW(None, recovery_message(code, language), 'Amika', 0x10)


def supervise(store, channel, app, exited_cleanly, incoming, outgoing, *, notify=show_error):
    prepared = None
    while line := incoming.readline(96):
        if line == b'abort\n':
            prepared = None
            continue
        if re.fullmatch(rb'prepare [0-9a-f]{64}\n', line) and prepared is None:
            try:
                prepared = validate_request(store, channel, line[8:-1].decode('ascii'))
            except Exception:
                outgoing.write(b'rejected\n')
            else:
                outgoing.write(b'prepared\n')
            outgoing.flush()
            continue
        if line != b'commit\n' or prepared is None:
            return 1
        try:
            if not exited_cleanly():
                raise UpdateError('busy')
            install(store, channel, app, prepared)
        except Exception as exc:
            code = exc.code if isinstance(exc, UpdateError) else 'installer'
            try:
                with store.owner():
                    if code in ('publisher', 'integrity'):
                        store.discard(prepared.release)
                    store.request(prepared.release, 'failed', prepared.language, code)
            except Exception:
                # An active launcher still owns the state. It will reconcile the request.
                pass
            notify(code, prepared.language)
            return 1
        return 0
    return 0


def verify_staged(folder, channel='prototype'):
    """Offline release audit. Never start an installer or consult the Windows user's state."""
    with pinned_file(folder / 'latest.json') as stream:
        raw = stream.read(MAX_MANIFEST + 1)
    with pinned_file(folder / 'latest.json.sig') as stream:
        signature = stream.read(65)
    release = authenticate(raw, signature, channel, __version__)
    if not release:
        raise UpdateError('downgrade')
    with verified_installer(folder / release.version / 'AmikaSetup.exe', release):
        return release.version


def main(argv):
    if len(argv) == 2 and argv[0] == '--verify-staged':
        try:
            print(verify_staged(Path(argv[1]).absolute()))
            return 0
        except Exception:
            return 1
    if len(argv) != 2 or argv[0] != '--supervise' or argv[1] not in windows.APP_IDS:
        return 2
    channel = argv[1]
    try:
        app = windows.registered(channel, __version__)
        paths = AppPaths.for_current_user(prototype=channel == 'prototype')
        store = UpdateStore(paths.root)
        if Path(sys.executable).parent != store.root:
            return 2
        with windows.owning_process(app) as exited_cleanly:
            return supervise(store, channel, app, exited_cleanly, sys.stdin.buffer, sys.stdout.buffer)
    except Exception:
        return 1
