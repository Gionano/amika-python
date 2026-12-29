"""Local staging for one application channel. No remote or user-chosen filenames."""

from contextlib import contextmanager
import ctypes as C
from ctypes import wintypes as W
from dataclasses import asdict, dataclass
import json
import os
from pathlib import Path
import re
import shutil
import stat

from amika.core.files import atomic_write
from .manifest import MAX_MANIFEST, UpdateError, authenticate, version_tuple

_MIB = 1024 * 1024
_PAYLOAD = re.compile(r'payload-[0-9a-f]{64}\.(part|exe)')
_HELPER = re.compile(r'helper-[0-9a-f]{64}\.exe')
_RECORDS = {'offer.bin', 'preferences.json', 'request.json', 'ready.json', 'owner.lock'}
_PHASES = {'requested', 'installing', 'confirmed', 'failed'}


def _plain(info, directory=False):
    return (not getattr(info, 'st_file_attributes', 0) & 0x400
            and (stat.S_ISDIR(info.st_mode) if directory else
                 stat.S_ISREG(info.st_mode) and info.st_nlink == 1))


def plain_path(path: Path, *, directory=False, missing=False):
    try:
        info = path.lstat()
    except FileNotFoundError:
        if missing:
            return None
        raise
    if not _plain(info, directory) or path.resolve(strict=True) != path.absolute():
        raise UpdateError('path')
    return info


@contextmanager
def pinned_file(path, *, write=False, create=False):
    """Keep the verified Windows file open without write/delete sharing through launch."""
    path = Path(path)
    plain_path(path, missing=create)
    mode = 'r+b' if write else 'rb'
    if os.name == 'nt':
        import msvcrt
        api = C.WinDLL('kernel32', use_last_error=True)
        api.CreateFileW.argtypes = (W.LPCWSTR, W.DWORD, W.DWORD, W.LPVOID, W.DWORD, W.DWORD, W.HANDLE)
        api.CreateFileW.restype = W.HANDLE
        api.CloseHandle.argtypes = (W.HANDLE,)
        # OPEN_REPARSE_POINT, CREATE_NEW or OPEN_EXISTING, no sharing for writers.
        handle = api.CreateFileW(str(path), 0xC0000000 if write else 0x80000000,
                                 0 if write else 1, None, 1 if create else 3, 0x00200000, None)
        if handle in (None, C.c_void_p(-1).value):
            raise C.WinError(C.get_last_error())
        try:
            fd = msvcrt.open_osfhandle(handle, os.O_BINARY | (os.O_RDWR if write else os.O_RDONLY))
        except BaseException:
            api.CloseHandle(handle)
            raise
    else:
        flags = os.O_NOFOLLOW | (os.O_RDWR if write else os.O_RDONLY)
        fd = os.open(path, flags | (os.O_CREAT | os.O_EXCL if create else 0), 0o600)
    with os.fdopen(fd, mode) as stream:
        info = os.fstat(stream.fileno())
        if not _plain(info) or path.resolve(strict=True) != path.absolute():
            raise UpdateError('path')
        yield stream


@dataclass(frozen=True)
class Preferences:
    auto_check: bool = True
    auto_download: bool = False
    snoozed: str = ''
    until: int = 0
    manual_only: str = ''

    def muted(self, version, now):
        return bool(version and self.snoozed == version and now < self.until)


class UpdateStore:
    def __init__(self, root: Path):
        self.root = Path(root).absolute() / 'updates'

    def file(self, name):
        if name not in _RECORDS and not (_PAYLOAD.fullmatch(name) or _HELPER.fullmatch(name)):
            raise UpdateError('path')
        if self.root.parent.resolve() != self.root.parent:
            raise UpdateError('path')
        self.root.parent.mkdir(parents=True, exist_ok=True)
        plain_path(self.root.parent, directory=True)
        self.root.mkdir(exist_ok=True)
        plain_path(self.root, directory=True)
        path = self.root / name
        plain_path(path, missing=True)
        return path

    @contextmanager
    def owner(self):
        """One writer per data directory. OS releases an abandoned file lock on exit."""
        try:
            path = self.file('owner.lock')
            lock = pinned_file(path, write=True, create=not path.exists())
            stream = lock.__enter__()
        except OSError:
            raise UpdateError('busy') from None
        try:
            if os.name != 'nt':
                import fcntl
                try:
                    fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except OSError:
                    raise UpdateError('busy') from None
            yield
        finally:
            lock.__exit__(None, None, None)

    def read(self, name, limit=4096):
        try:
            with pinned_file(self.file(name)) as stream:
                raw = stream.read(limit + 1)
        except FileNotFoundError:
            return None
        if len(raw) > limit:
            raise UpdateError('storage')
        return raw

    def record(self, name):
        raw = self.read(name)
        if raw is None:
            return None
        try:
            data = json.loads(raw.decode('utf-8'))
            if isinstance(data, dict):
                return data
        except (ValueError, RecursionError):
            pass
        raise UpdateError('storage')

    def write(self, name, data):
        atomic_write(self.file(name), json.dumps(data, separators=(',', ':')).encode('utf-8'))

    def preferences(self):
        data = self.record('preferences.json')
        if data is None:
            return Preferences()
        if (data.keys() != asdict(Preferences()).keys() or type(data['auto_check']) is not bool
                or type(data['auto_download']) is not bool or type(data['until']) is not int
                or not 0 <= data['until'] <= 2**53):
            raise UpdateError('storage')
        for name in ('snoozed', 'manual_only'):
            if data[name] != '':
                version_tuple(data[name])
        return Preferences(**data)

    def save_preferences(self, prefs):
        self.write('preferences.json', asdict(prefs))

    def offer(self, channel, current):
        raw = self.read('offer.bin', MAX_MANIFEST + 64)
        if raw is None:
            return None
        return authenticate(raw[64:], raw[:64], channel, current)

    def remember(self, data, signature):
        # One atomic record prevents pairing an old signature with a new manifest.
        atomic_write(self.file('offer.bin'), signature + data)

    def request(self, release, phase, language='en', error=''):
        if phase not in _PHASES or language not in ('en', 'id'):
            raise UpdateError('handoff')
        self.write('request.json', {'version': release.version, 'sha256': release.sha256,
                                    'phase': phase, 'language': language, 'error': error})

    def payload(self, release, *, partial=False):
        return self.file(f'payload-{release.sha256}.' + ('part' if partial else 'exe'))

    def discard(self, release):
        for partial in (True, False):
            self.payload(release, partial=partial).unlink(missing_ok=True)

    def prune(self, *, keep=None, helper=None):
        """Only remove known updater artifacts. Retain in-use helpers and unrelated data."""
        self.file('offer.bin')
        for child in self.root.iterdir():
            if ((_PAYLOAD.fullmatch(child.name) and helper is None and (not keep or keep.sha256 not in child.name))
                    or (_HELPER.fullmatch(child.name) and helper and child.name != helper)):
                try:
                    self.file(child.name).unlink(missing_ok=True)
                except (OSError, UpdateError):
                    pass

    def require_space(self, release, *, remaining=0, install_dir=None):
        # Allow for extraction and Inno's temporary files as well as the full download.
        install = 6 * release.size + 128 * _MIB
        needed = remaining + 16 * _MIB
        if install_dir is not None:
            install_dir = Path(install_dir)
            if self.root.drive == install_dir.drive:
                needed += install
            elif shutil.disk_usage(install_dir).free < install:
                raise UpdateError('install_space', required=install)
        if shutil.disk_usage(self.root).free < needed:
            raise UpdateError('space', required=needed)
