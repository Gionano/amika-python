"""Fixed authored scripts exported under retained worker-owned native leases.

Resources are bytes, never imported modules. The explicit data root and all
target parent directories must already exist. No resource download, arbitrary
catalog code, user-state discovery or recursive cleanup is permitted here.
"""

import ctypes
from ctypes import wintypes
from dataclasses import dataclass
import hashlib
import os
from pathlib import Path, PureWindowsPath
import re
import stat
import sys
import threading
import unicodedata

from .engine_manifest import MAX_RESOURCE_BYTES, validate_component

CHUNK_BYTES = 64 * 1024
_REGISTRY = {
    "bge-service": ("memory/embedding/service.py", "assets/managed-runtime/service.py"),
    "environment-verifier": ("setup/engine_verify.py", "assets/managed-runtime/engine_verify.py"),
    "amika-license": ("LICENSE", "LICENSE"),
}
_HEX = re.compile(r"[0-9a-f]{64}")
_RESERVED = re.compile(r"(?:CON|PRN|AUX|NUL|COM[1-9\u00b9\u00b2\u00b3]|LPT[1-9\u00b9\u00b2\u00b3])", re.I)
_owners = {}
_owners_lock = threading.Lock()


class EngineResourceError(RuntimeError):
    """Bounded codes exclude resource contents, paths and provider information."""

    def __init__(self, code, *, retained_owners=()):
        self.code = code
        self.retained_owners = tuple(retained_owners)
        super().__init__(code)


@dataclass(frozen=True)
class EngineResourceIdentity:
    id: str
    sha256: str
    size_bytes: int


@dataclass(frozen=True)
class ExportedResource:
    path: Path
    identity: EngineResourceIdentity
    owner: "EngineResourceOwner"

    def assert_identity(self):
        """Check the actual retained input immediately before child execution."""
        self.owner.assert_identity()


def _fail(code):
    raise EngineResourceError(code)


def _worker_guard(cancel=None):
    # Do not initialize Qt merely to read a resource in a headless CLI process.
    qt = sys.modules.get("PySide6.QtCore")
    if qt is not None:
        app = qt.QCoreApplication.instance()
        if app is not None and qt.QThread.currentThread() == app.thread():
            _fail("resource-gui-thread")
    if cancel is not None and (cancel() if callable(cancel) else cancel.is_set()):
        _fail("resource-cancelled")


def _registered(identifier):
    if type(identifier) is not str or identifier not in _REGISTRY:
        _fail("resource-identity")
    return _REGISTRY[identifier]


def _validate_identity(identity):
    if type(identity) is not EngineResourceIdentity:
        _fail("resource-identity")
    _registered(identity.id)
    if (type(identity.sha256) is not str or not _HEX.fullmatch(identity.sha256)
            or type(identity.size_bytes) is not int
            or not 0 < identity.size_bytes <= MAX_RESOURCE_BYTES):
        _fail("resource-identity")


def _resource_path(identifier):
    """Private fixed-path resolver; fixture replacement is never a public API."""
    source, frozen = _registered(identifier)
    if getattr(sys, "frozen", False):
        base = getattr(sys, "_MEIPASS", None)
        if not isinstance(base, str) or not base:
            _fail("resource-unavailable")
        return Path(base) / frozen
    package = Path(__file__).absolute().parents[1]
    return package.parents[1] / source if identifier == "amika-license" else package / source


def _component(part):
    normalized = unicodedata.normalize("NFKC", part)
    try:
        length = len(part.encode("utf-16-le"))
    except UnicodeError:
        _fail("resource-path")
    if (part in ("", ".", "..") or normalized in ("", ".", "..")
            or part.endswith((".", " ")) or normalized.endswith((".", " "))
            or length > 510
            or any(ord(ch) < 32 or ch in '<>:"|?*\\/' for ch in normalized)
            or _RESERVED.fullmatch(normalized.split(".")[0])):
        _fail("resource-path")


def _absolute(path):
    if isinstance(path, str) and any(part in (".", "..") for part in re.split(r"[\\/]", path)):
        _fail("resource-path")
    try:
        path = Path(path)
    except (TypeError, ValueError):
        _fail("resource-path")
    if (not path.is_absolute() or len(str(path)) > 4096 or len(path.parts) > 64
            or (os.name == "nt" and (len(path.drive) != 2 or path.drive[1] != ":"))):
        _fail("resource-path")
    for part in path.parts[1:]:
        _component(part)
    return path


def _target(data_root, relative):
    root = _absolute(data_root)
    if type(relative) is not str or not relative or len(relative) > 4096 or "\\" in relative:
        _fail("resource-path")
    windows = PureWindowsPath(relative)
    parts = relative.split("/")
    if windows.drive or windows.root or len(parts) > 32:
        _fail("resource-path")
    for part in parts:
        _component(part)
    return _absolute(root.joinpath(*parts))


class _Information(ctypes.Structure):
    _fields_ = [("attributes", wintypes.DWORD), ("created", wintypes.FILETIME),
                ("accessed", wintypes.FILETIME), ("written", wintypes.FILETIME),
                ("volume", wintypes.DWORD), ("size_high", wintypes.DWORD),
                ("size_low", wintypes.DWORD), ("links", wintypes.DWORD),
                ("index_high", wintypes.DWORD), ("index_low", wintypes.DWORD)]


def _resource_api():
    api = ctypes.WinDLL("kernel32", use_last_error=True)
    api.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
        wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    api.CreateFileW.restype = wintypes.HANDLE
    api.GetFileInformationByHandle.argtypes = [wintypes.HANDLE, ctypes.POINTER(_Information)]
    api.GetFileInformationByHandle.restype = wintypes.BOOL
    api.GetFinalPathNameByHandleW.argtypes = [wintypes.HANDLE, wintypes.LPWSTR,
                                           wintypes.DWORD, wintypes.DWORD]
    api.GetFinalPathNameByHandleW.restype = wintypes.DWORD
    api.ReadFile.argtypes = [wintypes.HANDLE, wintypes.LPVOID, wintypes.DWORD,
                            ctypes.POINTER(wintypes.DWORD), wintypes.LPVOID]
    api.ReadFile.restype = wintypes.BOOL
    api.WriteFile.argtypes = api.ReadFile.argtypes
    api.WriteFile.restype = wintypes.BOOL
    api.FlushFileBuffers.argtypes = [wintypes.HANDLE]
    api.FlushFileBuffers.restype = wintypes.BOOL
    api.SetFilePointerEx.argtypes = [wintypes.HANDLE, ctypes.c_int64,
                                   ctypes.POINTER(ctypes.c_int64), wintypes.DWORD]
    api.SetFilePointerEx.restype = wintypes.BOOL
    api.SetFileInformationByHandle.argtypes = [wintypes.HANDLE, ctypes.c_int,
                                               wintypes.LPVOID, wintypes.DWORD]
    api.SetFileInformationByHandle.restype = wintypes.BOOL
    api.CloseHandle.argtypes = [wintypes.HANDLE]
    api.CloseHandle.restype = wintypes.BOOL
    return api


def _node(info):
    if isinstance(info, _Information):
        return info.volume, info.index_high, info.index_low
    return info.st_dev, info.st_ino


def _size(info):
    return ((info.size_high << 32) | info.size_low
            if isinstance(info, _Information) else info.st_size)


def _stamp(info):
    if isinstance(info, _Information):
        return (_node(info), info.attributes, _size(info), info.links,
                info.written.dwLowDateTime, info.written.dwHighDateTime)
    return _node(info), info.st_mode, info.st_size, info.st_nlink, info.st_mtime_ns, info.st_ctime_ns


def _plain(info, *, directory=False):
    if isinstance(info, _Information):
        return (not info.attributes & 0x400 and bool(info.attributes & 0x10) == directory
                and (directory or info.links == 1))
    return (not getattr(info, "st_file_attributes", 0) & 0x400
            and (stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode))
            and (directory or info.st_nlink == 1))


def _native_info(api, handle, path, *, directory=False):
    info = _Information()
    if not api.GetFileInformationByHandle(handle, ctypes.byref(info)) or not _plain(
            info, directory=directory):
        _fail("resource-path")
    buffer = ctypes.create_unicode_buffer(4097)
    length = api.GetFinalPathNameByHandleW(handle, buffer, len(buffer), 0)
    if not 0 < length < len(buffer):
        _fail("resource-path")
    # Reject short-name, device, junction and alternate path spellings.
    if buffer.value.removeprefix("\\\\?\\").rstrip("\\").casefold() != str(path).rstrip(
            "\\").casefold():
        _fail("resource-path")
    return info


class EngineResourceOwner:
    """Retain exact file/ancestry handles and never replay a successful close."""

    def __init__(self, path, *, exporting=False):
        self.path = path
        self.api = _resource_api() if os.name == "nt" else None
        self.handle = None
        self.file = None
        self.pins = []
        self.node = None
        self.identity = None
        self.owned_bytes = b""
        self.exporting = exporting
        self.cleanup_owed = False
        self.cleanup_mode = False
        self.cleanup_invalid = False
        self.delete_pending = False
        self.lock = threading.Lock()

    @property
    def cleanup_pending(self):
        return self.cleanup_owed or self.handle is not None or self.file is not None or bool(self.pins)

    def retain(self):
        with _owners_lock:
            _owners[id(self)] = self

    def _info(self):
        if self.api is not None:
            return _native_info(self.api, self.handle, self.path)
        info = os.fstat(self.file.fileno())
        current = self.path.lstat()
        if not _plain(info) or not _plain(current) or _node(current) != _node(info):
            _fail("resource-path")
        return info

    def _assert_node(self):
        info = self._info()
        if _node(info) != self.node:
            _fail("resource-changed")
        for path, handle, node in self.pins:
            info = (_native_info(self.api, handle, path, directory=True)
                    if self.api is not None else os.fstat(handle))
            if not _plain(info, directory=True) or _node(info) != node:
                _fail("resource-changed")
            if self.api is None and _node(path.lstat()) != node:
                _fail("resource-changed")

    def read(self, size):
        _worker_guard()
        if not 0 <= size <= CHUNK_BYTES:
            _fail("resource-limit")
        if self.api is None:
            return self.file.read(size)
        buffer, count = ctypes.create_string_buffer(size), wintypes.DWORD()
        if not self.api.ReadFile(self.handle, buffer, size, ctypes.byref(count), None):
            _fail("resource-read")
        if count.value > size:
            _fail("resource-read")
        return buffer.raw[:count.value]

    def _seek_start(self):
        if self.api is None:
            self.file.seek(0)
        elif not self.api.SetFilePointerEx(self.handle, 0, None, 0):
            _fail("resource-read")

    def _assert_bytes(self, raw):
        self._assert_node()
        if _size(self._info()) != len(raw):
            _fail("resource-changed")
        self._seek_start()
        offset = 0
        while offset < len(raw):
            chunk = self.read(min(CHUNK_BYTES, len(raw) - offset))
            if not chunk or chunk != raw[offset:offset + len(chunk)]:
                _fail("resource-changed")
            offset += len(chunk)
        self._assert_node()

    def assert_identity(self):
        _worker_guard()
        with self.lock:
            if (self.identity is None or self.cleanup_mode or self.delete_pending or not self.exporting
                    or self.handle is None and self.file is None):
                _fail("resource-unavailable")
            self._assert_bytes(self.owned_bytes)
            if (len(self.owned_bytes) != self.identity.size_bytes
                    or hashlib.sha256(self.owned_bytes).hexdigest() != self.identity.sha256):
                _fail("resource-changed")

    def retry_cleanup(self):
        _worker_guard()
        with self.lock:
            try:
                if self.cleanup_owed:
                    if not self.delete_pending:
                        if self.api is not None:
                            # CPython CRT readers cannot open a file while an
                            # existing handle requests DELETE access. Keep the
                            # nondeletable execution pin until child exit, then
                            # admit an exclusive cleanup handle against its
                            # saved native node and bytes. Replacement bytes
                            # during this transition never authorize deletion.
                            if not self.cleanup_mode or self.cleanup_invalid:
                                if self.handle is not None:
                                    if not self.api.CloseHandle(self.handle):
                                        _fail("resource-cleanup")
                                    self.handle = None
                                self.cleanup_mode, self.cleanup_invalid = True, False
                            if self.handle is None:
                                handle = self.api.CreateFileW(str(self.path), 0x80000000 | 0x10000,
                                                              0, None, 3, 0x00200000, None)
                                if handle in (None, ctypes.c_void_p(-1).value):
                                    _fail("resource-cleanup")
                                self.handle = handle
                            try:
                                self._assert_bytes(self.owned_bytes)
                            except (EngineResourceError, OSError):
                                self.cleanup_invalid = True
                                # Release an unadmitted replacement if possible;
                                # a failed close retains its exact handle.
                                if self.api.CloseHandle(self.handle):
                                    self.handle = None
                                    self.cleanup_invalid = False
                                raise
                            disposition = wintypes.BOOL(True)
                            if not self.api.SetFileInformationByHandle(self.handle, 4,
                                    ctypes.byref(disposition), ctypes.sizeof(disposition)):
                                _fail("resource-cleanup")
                        else:
                            self._assert_bytes(self.owned_bytes)
                            self.path.unlink()
                        self.delete_pending = True
                if self.file is not None:
                    self.file.close()
                    self.file = None
                if self.handle is not None:
                    if not self.api.CloseHandle(self.handle):
                        _fail("resource-cleanup")
                    self.handle = None
                if self.delete_pending:
                    self.cleanup_owed = False
                for pin in tuple(self.pins):
                    if self.api is not None:
                        if not self.api.CloseHandle(pin[1]):
                            _fail("resource-cleanup")
                    else:
                        os.close(pin[1])
                    self.pins.remove(pin)
            except (EngineResourceError, OSError, RuntimeError):
                self.retain()
                return False
            with _owners_lock:
                _owners.pop(id(self), None)
            return True

    def close(self):
        if not self.retry_cleanup():
            raise EngineResourceError("resource-cleanup", retained_owners=(self,))


def _open(path, *, exporting=False):
    path = _absolute(path)
    owner = EngineResourceOwner(path, exporting=exporting)
    try:
        for parent in (*reversed(path.parent.parents), path.parent):
            if owner.api is not None:
                # Mutable ancestry must allow child-file rename/delete, while
                # retaining the directory itself against replacement.
                handle = owner.api.CreateFileW(str(parent), 0x81, 0x3 if exporting else 0x1,
                                               None, 3, 0x00200000 | 0x02000000, None)
                if handle in (None, ctypes.c_void_p(-1).value):
                    _fail("resource-path" if exporting else "resource-unavailable")
                owner.pins.append((parent, handle, None))
                info = _native_info(owner.api, handle, parent, directory=True)
            else:
                handle = os.open(parent, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
                                 | getattr(os, "O_NOFOLLOW", 0))
                owner.pins.append((parent, handle, None))
                info = os.fstat(handle)
                if not _plain(info, directory=True) or _node(parent.lstat()) != _node(info):
                    _fail("resource-path")
            owner.pins[-1] = parent, handle, _node(info)
        if owner.api is not None:
            owner.handle = owner.api.CreateFileW(str(path),
                0x80000000 | 0x40000000 if exporting else 0x80000000,
                0x1, None, 1 if exporting else 3, 0x00200000, None)
            if owner.handle in (None, ctypes.c_void_p(-1).value):
                owner.handle = None
                _fail("resource-target-unavailable" if exporting else "resource-unavailable")
        else:
            flags = (os.O_RDWR | os.O_CREAT | os.O_EXCL if exporting else os.O_RDONLY)
            fd = os.open(path, flags | getattr(os, "O_NOFOLLOW", 0), 0o600)
            owner.file = os.fdopen(fd, "r+b" if exporting else "rb")
        # Register creation before any subsequent validation can fail.
        if exporting:
            owner.cleanup_owed = True
            owner.retain()
        owner.node = _node(owner._info())
        return owner
    except BaseException as error:
        if not owner.retry_cleanup():
            raise EngineResourceError("resource-cleanup", retained_owners=(owner,)) from None
        if isinstance(error, OSError):
            raise EngineResourceError("resource-target-unavailable" if exporting
                                      else "resource-unavailable") from None
        raise


def _read_identity(identifier, expected=None, *, cancel=None):
    _worker_guard(cancel)
    owner = _open(_resource_path(identifier))
    try:
        before = owner._info()
        size = _size(before)
        if not 0 < size <= MAX_RESOURCE_BYTES:
            _fail("resource-limit")
        if expected is not None and size != expected.size_bytes:
            _fail("resource-changed")
        raw = bytearray()
        while chunk := owner.read(CHUNK_BYTES):
            _worker_guard(cancel)
            raw.extend(chunk)
            if len(raw) > size or len(raw) > MAX_RESOURCE_BYTES:
                _fail("resource-changed")
        _worker_guard(cancel)
        owner._assert_node()
        if _stamp(before) != _stamp(owner._info()):
            _fail("resource-changed")
        identity = EngineResourceIdentity(identifier, hashlib.sha256(raw).hexdigest(), len(raw))
        if len(raw) != size or expected is not None and identity != expected:
            _fail("resource-changed")
        return identity, bytes(raw)
    finally:
        owner.close()


def resource_identity(identifier, *, cancel=None):
    """Capture a fixed resource's exact byte identity without executing it."""
    _registered(identifier)
    return _read_identity(identifier, cancel=cancel)[0]


def read_resource(identity, *, cancel=None):
    """Read only the registered resource matching the caller's expected bytes."""
    _validate_identity(identity)
    return _read_identity(identity.id, identity, cancel=cancel)[1]


def read_bundled_component(component, *, cancel=None):
    """Read an Amika-bundled catalog source using its reviewed size and hash."""
    validate_component(component)
    if not component.bundled:
        _fail("resource-identity")
    identifier = component.url.partition(":")[2]
    return read_resource(EngineResourceIdentity(identifier, component.sha256,
                                                component.size_bytes), cancel=cancel)


def export_resource(identity, *, data_root, target_relative, cancel=None):
    """Exclusively export expected bytes and retain ownership through child exit."""
    _validate_identity(identity)
    target = _target(data_root, target_relative)
    raw = read_resource(identity, cancel=cancel)
    _worker_guard(cancel)
    owner = _open(target, exporting=True)
    try:
        for offset in range(0, len(raw), CHUNK_BYTES):
            _worker_guard(cancel)
            chunk = raw[offset:offset + CHUNK_BYTES]
            if owner.api is None:
                count = owner.file.write(chunk)
                owner.owned_bytes += chunk[:count]
                if count != len(chunk):
                    _fail("resource-write")
            else:
                buffer, count = ctypes.create_string_buffer(chunk), wintypes.DWORD()
                succeeded = owner.api.WriteFile(owner.handle, buffer, len(chunk),
                                                 ctypes.byref(count), None)
                if count.value <= len(chunk):
                    owner.owned_bytes += chunk[:count.value]
                if not succeeded or count.value != len(chunk):
                    _fail("resource-write")
        if owner.api is None:
            owner.file.flush()
            os.fsync(owner.file.fileno())
        elif not owner.api.FlushFileBuffers(owner.handle):
            _fail("resource-write")
        owner.identity = identity
        _worker_guard(cancel)
        owner.assert_identity()
        return ExportedResource(target, identity, owner)
    except BaseException:
        if not owner.retry_cleanup():
            raise EngineResourceError("resource-cleanup", retained_owners=(owner,)) from None
        raise
