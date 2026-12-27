"""Worker-only immutable engine storage and exact provenance admission.

No discovery of existing user state or recursive deletion occurs here. Each
selected plan has an isolated tree; its final receipt is the publication point.
"""

from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
import ctypes
import hashlib
import json
import os
from pathlib import Path, PureWindowsPath
import re
import stat
import sys
import threading
import time
import unicodedata
import uuid

from amika.avatar.physics import _pin_cache, _pin_directory, _DirectoryInformation, _directory_api
from amika.avatar.snapshot import _read_pin
from amika.core.files import StorageError, _process_is_dead

CHUNK_BYTES = 1024 * 1024
MAX_ENTRIES = 100_000
MAX_FILE_BYTES = 128 * 1024**3
MAX_TREE_BYTES = 512 * 1024**3
MAX_JSON_BYTES = 32 * 1024**2
MAX_DEPTH = 64
TRANSACTION_READ_RETRY_SECONDS = .25
_HEX = re.compile(r"[0-9a-f]{64}")
_RESERVED = re.compile(r"(?:CON|PRN|AUX|NUL|COM[1-9¹²³]|LPT[1-9¹²³])", re.I)
_recovery_handles = {}
_recovery_handles_lock = threading.Lock()
_active_exclusions = {}
_active_exclusions_lock = threading.Lock()


class EngineInstallError(RuntimeError):
    def __init__(self, code="storage", *, retained_owners=()):
        self.code = code
        self.retained_owners = tuple(retained_owners)
        super().__init__(f"Managed engine operation failed: {code}.")


def guard(cancel=None):
    if cancel is not None and (cancel() if callable(cancel) else cancel.is_set()):
        raise EngineInstallError("cancelled")


def _marker_exists(path):
    return os.path.lexists(path)


def _recovery_api():
    from ctypes import wintypes
    api = _directory_api()
    api.ReadFile.argtypes = [wintypes.HANDLE, wintypes.LPVOID, wintypes.DWORD,
                            ctypes.POINTER(wintypes.DWORD), wintypes.LPVOID]
    api.ReadFile.restype = wintypes.BOOL
    api.WriteFile.argtypes = api.ReadFile.argtypes
    api.WriteFile.restype = wintypes.BOOL
    api.FlushFileBuffers.argtypes = [wintypes.HANDLE]
    api.FlushFileBuffers.restype = wintypes.BOOL
    api.SetFileInformationByHandle.argtypes = [wintypes.HANDLE, ctypes.c_int,
                                               wintypes.LPVOID, wintypes.DWORD]
    api.SetFileInformationByHandle.restype = wintypes.BOOL
    return api


class RecoveryHandle:
    """Thread-independent native close with retained exclusion and child handles."""
    def __init__(self, api, handle, *, resources=None, root=None, close_handle_first=False):
        self.api, self.handle = api, handle
        self.resources = resources
        self.root = root
        self.close_handle_first = close_handle_first
        self.active = False
        self.children = []
        self.lock = threading.Lock()

    @property
    def cleanup_pending(self):
        return (self.handle is not None or self.resources is not None
                or any(child.cleanup_pending for child in self.children))

    def retain(self):
        with _recovery_handles_lock:
            _recovery_handles[id(self)] = self

    def retry_cleanup(self):
        with self.lock:
            for child in tuple(self.children):
                if not child.retry_cleanup():
                    self.retain()
                    return False
                self.children.remove(child)
            if self.close_handle_first and self.handle is not None:
                if not self.api.CloseHandle(self.handle):
                    self.retain()
                    return False
                self.handle = None
            if self.resources is not None:
                try:
                    if not self.resources.retry_cleanup():
                        self.retain()
                        return False
                except (OSError, RuntimeError):
                    self.retain()
                    return False
                self.resources = None
            if self.handle is not None:
                if not self.api.CloseHandle(self.handle):
                    self.retain()
                    return False
                self.handle = None
            with _recovery_handles_lock:
                _recovery_handles.pop(id(self), None)
            return True


class RecoveryPins:
    """Close tracked ancestor handles before the guard, keeping the leaf last."""
    def __init__(self):
        self.handles = []

    def retry_cleanup(self):
        for handle in tuple(self.handles):
            if not handle.retry_cleanup():
                return False
            self.handles.remove(handle)
        return True

    def close(self):
        return self.retry_cleanup()


def _recovery_pins(root, api):
    pins = RecoveryPins()
    try:
        for path in (*reversed(root.parents), root):
            handle = api.CreateFileW(str(path), 0x1 | 0x80, 0x1, None, 3,
                                     0x00200000 | 0x02000000, None)
            if handle is None or handle == ctypes.c_void_p(-1).value:
                raise StorageError("LOCK_UNKNOWN")
            owner = RecoveryHandle(api, handle, root=root)
            pins.handles.append(owner)
            info = _DirectoryInformation()
            if (not api.GetFileInformationByHandle(handle, ctypes.byref(info))
                    or not info.attributes & 0x10 or info.attributes & 0x400):
                raise StorageError("LOCK_UNKNOWN")
        return pins
    except BaseException:
        if not pins.retry_cleanup():
            raise EngineInstallError("recovery_cleanup", retained_owners=tuple(pins.handles))
        raise


def _acquire_exclusion(root, *, cancel=None):
    """CREATE_NEW+delete-on-close is atomic and needs no owning-thread release."""
    guard(cancel)
    if os.name != "nt":
        raise EngineInstallError("windows_recovery_required")
    pins = None
    try:
        api = _recovery_api()
        pins = _recovery_pins(root, api)
        path = root / "recovery.guard"
        handle = api.CreateFileW(str(path), 0x80000000 | 0x40000000 | 0x10000,
                                 0, None, 1, 0x04000000 | 0x00200000, None)
        if handle is None or handle == ctypes.c_void_p(-1).value:
            if _marker_exists(path) or ctypes.get_last_error() in (5, 32, 80, 183):
                raise StorageError("LOCK_BUSY")
            raise StorageError()
        owner = RecoveryHandle(api, handle, resources=pins, root=root, close_handle_first=True)
        pins = None
        return owner
    finally:
        if pins is not None:
            if not pins.retry_cleanup():
                raise EngineInstallError("recovery_cleanup", retained_owners=tuple(pins.handles))


@contextmanager
def _operation_exclusion(root, *, cancel=None):
    with _recovery_handles_lock:
        if any(getattr(retained, "root", None) is not None and retained.cleanup_pending
                and os.path.normcase(str(retained.root)) == os.path.normcase(str(root))
                for retained in _recovery_handles.values()):
            raise StorageError("LOCK_BUSY")
    owner = _acquire_exclusion(root, cancel=cancel)
    key = os.path.normcase(str(root))
    with _active_exclusions_lock:
        owner.active = True
        _active_exclusions[key] = owner
    try:
        guard(cancel)
        yield owner
    except EngineInstallError as error:
        for retained in error.retained_owners:
            if isinstance(retained, WriterLease):
                if retained.exclusion is None:
                    retained.exclusion = owner
                    owner.children.append(retained.marker)
                with _recovery_handles_lock:
                    _recovery_handles.pop(id(retained), None)
            elif retained is not owner and retained not in owner.children:
                owner.children.append(retained)
        raise
    finally:
        with _active_exclusions_lock:
            owner.active = False
            _active_exclusions.pop(key, None)
        # Child markers close first; the guard and its ancestry stay held on failure.
        if not owner.retry_cleanup():
            raise EngineInstallError("recovery_cleanup", retained_owners=(owner,))


def _lock_identity(value):
    return (value.attributes, value.volume, value.index_high, value.index_low,
            value.size_high, value.size_low, value.links,
            value.written.dwLowDateTime, value.written.dwHighDateTime)


class WriterMarker(RecoveryHandle):
    """Delete the original writer file before releasing its ancestry pins."""
    def __init__(self, api, handle, *, resources):
        super().__init__(api, handle, resources=resources)
        self.identity = None
        self.disposed = False

    def capture_identity(self):
        info = _DirectoryInformation()
        if (not self.api.GetFileInformationByHandle(self.handle, ctypes.byref(info))
                or info.attributes & (0x10 | 0x400) or info.links != 1):
            raise StorageError("LOCK_UNKNOWN")
        self.identity = _lock_identity(info)

    def retry_cleanup(self):
        with self.lock:
            if self.handle is not None:
                if not self.disposed:
                    info = _DirectoryInformation()
                    if (self.identity is None
                            or not self.api.GetFileInformationByHandle(self.handle, ctypes.byref(info))
                            or _lock_identity(info) != self.identity):
                        self.retain()
                        return False
                    disposition = ctypes.c_ubyte(1)
                    if not self.api.SetFileInformationByHandle(self.handle, 4,
                            ctypes.byref(disposition), ctypes.sizeof(disposition)):
                        self.retain()
                        return False
                    self.disposed = True
                if not self.api.CloseHandle(self.handle):
                    self.retain()
                    return False
                self.handle = None
            if self.resources is not None:
                if not self.resources.retry_cleanup():
                    self.retain()
                    return False
                self.resources = None
            with _recovery_handles_lock:
                _recovery_handles.pop(id(self), None)
            return True


class WriterLease:
    """Retain a separate admission guard through every native cleanup retry."""
    def __init__(self, root, marker):
        self.root, self.marker = root, marker
        self.exclusion = None
        self.borrowed = False
        self.lock = threading.Lock()

    @property
    def cleanup_pending(self):
        return self.marker.cleanup_pending or (self.exclusion is not None
                                                and self.exclusion.cleanup_pending)

    def retain(self):
        with _recovery_handles_lock:
            _recovery_handles[id(self)] = self

    def retry_cleanup(self):
        with self.lock:
            if self.exclusion is None and self.marker.cleanup_pending:
                with _active_exclusions_lock:
                    active = _active_exclusions.get(os.path.normcase(str(self.root)))
                    if active is not None:
                        with active.lock:
                            active.children.append(self.marker)
                        self.exclusion, self.borrowed = active, True
                if self.exclusion is None:
                    try:
                        self.exclusion = _acquire_exclusion(self.root)
                    except (StorageError, EngineInstallError):
                        self.retain()
                        return False
                    self.exclusion.children.append(self.marker)
            if self.exclusion is not None and self.borrowed:
                with self.exclusion.lock:
                    if not self.marker.retry_cleanup():
                        self.retain()
                        return False
                    if self.marker in self.exclusion.children:
                        self.exclusion.children.remove(self.marker)
                if self.exclusion.active:
                    self.exclusion = None
                self.borrowed = False
            if self.exclusion is not None:
                if not self.exclusion.retry_cleanup():
                    self.retain()
                    return False
                self.exclusion = None
            with _recovery_handles_lock:
                _recovery_handles.pop(id(self), None)
            return True

    def close(self):
        if not self.retry_cleanup():
            raise EngineInstallError("writer_cleanup", retained_owners=(self,))


def _create_writer(path):
    from ctypes import wintypes
    path = Path(path).with_name(Path(path).name + ".lock")
    api = _recovery_api()
    pins = _recovery_pins(path.parent, api)
    marker = None
    try:
        handle = api.CreateFileW(str(path), 0x80000000 | 0x40000000 | 0x10000,
                                 0x1, None, 1, 0x00200000, None)
        if handle is None or handle == ctypes.c_void_p(-1).value:
            if _marker_exists(path) or ctypes.get_last_error() in (5, 32, 80, 183):
                raise StorageError("LOCK_BUSY")
            raise StorageError()
        marker = WriterMarker(api, handle, resources=pins)
        pins = None
        lease = WriterLease(path.parent, marker)
        raw = json_bytes({"format": 1, "pid": os.getpid(), "token": uuid.uuid4().hex})
        buffer, written = ctypes.create_string_buffer(raw), wintypes.DWORD()
        succeeded = api.WriteFile(handle, buffer, len(raw), ctypes.byref(written), None)
        marker.capture_identity()
        if not succeeded or written.value != len(raw) or not api.FlushFileBuffers(handle):
            raise StorageError()
        return lease
    except BaseException:
        if marker is not None:
            lease.retain()
            raise EngineInstallError("writer_cleanup", retained_owners=(lease,))
        raise
    finally:
        if pins is not None and not pins.retry_cleanup():
            raise EngineInstallError("writer_cleanup", retained_owners=tuple(pins.handles))


@contextmanager
def writer_lock(path):
    """Engine-local writer ownership never deletes by a later pathname lookup."""
    owner = _create_writer(path)
    try:
        yield owner
    finally:
        prior = sys.exception()
        try:
            owner.close()
        except EngineInstallError as error:
            retained = error.retained_owners
            if isinstance(prior, EngineInstallError):
                retained += tuple(item for item in prior.retained_owners if item not in retained)
            raise EngineInstallError("writer_cleanup", retained_owners=retained) from None


def _lock_owner(raw):
    try:
        value = _decode_json(raw)
        if (not isinstance(value, dict) or set(value) != {"format", "pid", "token"}
                or type(value["format"]) is not int or value["format"] != 1
                or type(value["pid"]) is not int or not 0 < value["pid"] < 2**32
                or not isinstance(value["token"], str)
                or re.fullmatch(r"[0-9a-f]{32}", value["token"]) is None):
            raise ValueError()
        return value
    except (ValueError, TypeError, EngineInstallError, UnicodeError, RecursionError):
        raise StorageError("LOCK_UNKNOWN") from None


def _lock_snapshot(api, handle):
    from ctypes import wintypes
    info = _DirectoryInformation()
    if (not api.GetFileInformationByHandle(handle, ctypes.byref(info))
            or info.attributes & (0x10 | 0x400) or info.links != 1
            or info.size_high or not 0 < info.size_low <= 1024):
        raise StorageError("LOCK_UNKNOWN")
    buffer, read = ctypes.create_string_buffer(1025), wintypes.DWORD()
    if (not api.ReadFile(handle, buffer, 1025, ctypes.byref(read), None)
            or read.value != info.size_low):
        raise StorageError("LOCK_UNKNOWN")
    after = _DirectoryInformation()
    if (not api.GetFileInformationByHandle(handle, ctypes.byref(after))
            or _lock_identity(after) != _lock_identity(info)):
        raise StorageError("LOCK_UNKNOWN")
    return buffer.raw[:read.value], _lock_identity(info)


def _recover_markers(root, exclusion, *, cancel=None):
    """Prove every record before changing any; delete through held exact handles."""
    records = []
    try:
        for name in ("install.lock", "install.lock.recovery", "proof.lock", "proof.lock.recovery"):
            guard(cancel)
            path = root / name
            if not _marker_exists(path):
                continue
            api = _recovery_api()
            # A live writer must remain able to finish and remove its own marker.
            handle = api.CreateFileW(str(path), 0x80000000, 0x1 | 0x2 | 0x4, None, 3,
                                     0x00200000, None)
            if handle is None or handle == ctypes.c_void_p(-1).value:
                raise StorageError("LOCK_UNKNOWN")
            owner = RecoveryHandle(api, handle)
            exclusion.children.append(owner)
            before, identity = _lock_snapshot(api, handle)
            record = _lock_owner(before)
            guard(cancel)
            if not _process_is_dead(record["pid"]):
                raise StorageError("LOCK_BUSY")
            guard(cancel)
            if not owner.retry_cleanup():
                raise EngineInstallError("recovery_cleanup", retained_owners=(exclusion,))
            exclusion.children.remove(owner)
            handle = api.CreateFileW(str(path), 0x80000000 | 0x10000, 0, None, 3,
                                     0x00200000, None)
            if handle is None or handle == ctypes.c_void_p(-1).value:
                raise StorageError("LOCK_UNKNOWN")
            owner = RecoveryHandle(api, handle)
            exclusion.children.append(owner)
            current, current_identity = _lock_snapshot(api, handle)
            if current != before or current_identity != identity:
                raise StorageError("LOCK_UNKNOWN")
            guard(cancel)
            records.append(owner)
        guard(cancel)
        for owner in records:
            guard(cancel)
            disposition = ctypes.c_ubyte(1)
            if not owner.api.SetFileInformationByHandle(owner.handle, 4,
                    ctypes.byref(disposition), ctypes.sizeof(disposition)):
                raise StorageError("LOCK_UNKNOWN")
    finally:
        for owner in tuple(exclusion.children):
            if owner.retry_cleanup():
                exclusion.children.remove(owner)


@contextmanager
def pin_mutable(root, *, create=False):
    """Strict ancestry pins block moves and in-place reparse changes.

    Child JSON updates use exact existing handles and an immutable transaction;
    they never need a parent directory rename permission.
    """
    with _pin_cache(Path(root), create=create):
        yield


def safe_relative(value):
    if not isinstance(value, str) or not value or "\\" in value:
        raise EngineInstallError("unsafe_path")
    windows = PureWindowsPath(value)
    parts = value.split("/")
    if (windows.drive or windows.is_absolute() or value.startswith("/")
            or len(parts) > MAX_DEPTH or len(value.encode("utf-8")) > 4096):
        raise EngineInstallError("unsafe_path")
    for part in parts:
        if (part in ("", ".", "..") or part.endswith((".", " "))
                or len(part.encode("utf-16-le")) > 510
                or any(ord(ch) < 32 or ch in '<>:"|?*' for ch in part)
                or _RESERVED.fullmatch(part.split(".")[0])):
            raise EngineInstallError("unsafe_path")
    return value


def alias(value):
    return unicodedata.normalize("NFKC", value).casefold()


def plain(info, *, directory=False):
    return (not getattr(info, "st_file_attributes", 0) & 0x400
            and (stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode))
            and (directory or info.st_nlink == 1))


def _pairs(items):
    result = {}
    for key, value in items:
        if key in result:
            raise EngineInstallError("invalid_receipt")
        result[key] = value
    return result


def json_bytes(value):
    result = json.dumps(value, sort_keys=True, separators=(",", ":"),
                        ensure_ascii=True, allow_nan=False).encode("utf-8")
    if len(result) > MAX_JSON_BYTES:
        raise EngineInstallError("receipt_limit")
    return result


def json_exists(path):
    path = Path(path)
    return path.exists() or path.with_name(path.name + ".transaction").exists()


def read_json(path):
    path = Path(path)
    with _pin_cache(path.parent):
        return _read_json_locked(path)


def _read_json_locked(path):
    path = Path(path)
    with _pin_cache(path.parent):
        try:
            with _read_pin(path, snapshot_file=True) as stream:
                raw = stream.read(MAX_JSON_BYTES + 1)
        except FileNotFoundError:
            if not path.with_name(path.name + ".transaction").exists():
                raise
            raw = b""
    if len(raw) > MAX_JSON_BYTES:
        raise EngineInstallError("receipt_limit")
    try:
        transaction = path.with_name(path.name + ".transaction")
        pending = _read_json_transaction(transaction)
        if pending is not None:
            record = _decode_json(pending)
            before, after = _transaction_bytes(record)
            if raw != before and raw != after and not after.startswith(raw):
                raise EngineInstallError("metadata_changed")
            return record["after"]
        return _decode_json(raw)
    except (ValueError, RecursionError, UnicodeError):
        raise EngineInstallError("invalid_receipt") from None


def _decode_json(raw):
    if len(raw) > MAX_JSON_BYTES:
        raise EngineInstallError("receipt_limit")
    return json.loads(raw, object_pairs_hook=_pairs,
                      parse_constant=lambda _: (_ for _ in ()).throw(ValueError()))


def _transaction_bytes(record):
    if (not isinstance(record, dict) or set(record) != {"version", "before", "after"}
            or type(record["version"]) is not int or record["version"] != 1):
        raise EngineInstallError("invalid_receipt")
    return None if record["before"] is None else json_bytes(record["before"]), json_bytes(record["after"])


def _bytes_record(raw):
    return {"size_bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}


def _read_json_transaction(transaction):
    """Wait briefly for a deleted Windows name to disappear or become readable.

    Only failed handle creation is retried. Read/close errors keep their existing
    failure behavior; denial itself never establishes absence or completion.
    """
    deadline = time.monotonic() + TRANSACTION_READ_RETRY_SECONDS
    while True:
        with ExitStack() as pins:
            try:
                stream = pins.enter_context(_read_pin(transaction, snapshot_file=True))
            except FileNotFoundError as error:
                if (os.name == "nt" and (len(error.args) < 2
                        or error.args[1] != "The snapshot file could not be pinned.")):
                    raise
                return None
            except OSError as error:
                remaining = deadline - time.monotonic()
                if (os.name != "nt" or error.errno not in (5, 32)
                        or len(error.args) < 2 or error.args[1] != "The snapshot file could not be pinned."
                        or remaining <= 0):
                    raise
                time.sleep(min(.005, remaining))
                continue
            return stream.read(MAX_JSON_BYTES + 1)


def _finish_json_transaction(path):
    transaction = path.with_name(path.name + ".transaction")
    pending = _read_json_transaction(transaction)
    if pending is None:
        return
    record = _decode_json(pending)
    before, after = _transaction_bytes(record)
    with open_write(path, update=path.exists()) as output:
        output.seek(0)
        current = output.read(MAX_JSON_BYTES + 1) if path.stat().st_size else b""
        if current != before and current != after and not after.startswith(current):
            raise EngineInstallError("metadata_changed")
        output.seek(0)
        output.truncate()
        output.write(after)
    delete_owned(transaction, _bytes_record(pending))


@contextmanager
def open_write(path, *, append=False, update=False):
    """Create exclusively or append through a non-inheritable plain-node handle."""
    path = Path(path)
    with pin_mutable(path.parent, create=True):
        if os.name != "nt":
            flags = (os.O_RDWR if append or update else os.O_WRONLY)
            flags |= os.O_APPEND if append else 0 if update else os.O_CREAT | os.O_EXCL
            flags |= getattr(os, "O_NOFOLLOW", 0)
            fd = os.open(path, flags, 0o600)
        else:
            from ctypes import wintypes
            import msvcrt
            api = ctypes.WinDLL("kernel32", use_last_error=True)
            api.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
            api.CreateFileW.restype = wintypes.HANDLE
            api.CloseHandle.argtypes = [wintypes.HANDLE]
            api.CloseHandle.restype = wintypes.BOOL
            access = 0x40000000 | (0x80000000 if append or update else 0)
            handle = api.CreateFileW(str(path), access, 0, None,
                                    3 if append or update else 1, 0x00200000, None)
            if handle is None or handle == ctypes.c_void_p(-1).value:
                raise EngineInstallError("storage")
            try:
                fd = msvcrt.open_osfhandle(handle, (os.O_RDWR if append or update else os.O_WRONLY) | os.O_BINARY
                                          | getattr(os, "O_NOINHERIT", 0))
            except BaseException:
                api.CloseHandle(handle)
                raise
        with os.fdopen(fd, "a+b" if append else "r+b" if update else "wb") as stream:
            if not plain(os.fstat(stream.fileno())):
                raise EngineInstallError("unsafe_path")
            if append:
                stream.seek(0, os.SEEK_END)
            yield stream
            stream.flush()
            os.fsync(stream.fileno())


def delete_owned(path, expected):
    """Delete through the same exclusive Windows handle that verifies its bytes."""
    path = Path(path)
    with pin_mutable(path.parent):
        if os.name != "nt":
            with _read_pin(path, snapshot_file=True) as stream:
                before = os.fstat(stream.fileno())
                if before.st_size != expected.get("size_bytes") or before.st_size > MAX_FILE_BYTES:
                    raise EngineInstallError("cleanup_changed")
                digest = hashlib.file_digest(stream, "sha256").hexdigest()
                if {"size_bytes": before.st_size, "sha256": digest} != expected:
                    raise EngineInstallError("cleanup_changed")
                current = path.stat(follow_symlinks=False)
                if (current.st_dev, current.st_ino) != (before.st_dev, before.st_ino):
                    raise EngineInstallError("cleanup_changed")
                path.unlink()
            return
        import msvcrt
        from ctypes import wintypes
        api = _directory_api()
        api.SetFileInformationByHandle.argtypes = [wintypes.HANDLE, ctypes.c_int,
                                                   wintypes.LPVOID, wintypes.DWORD]
        api.SetFileInformationByHandle.restype = wintypes.BOOL
        handle = api.CreateFileW(str(path), 0x80000000 | 0x10000, 0, None, 3, 0x00200000, None)
        if handle is None or handle == ctypes.c_void_p(-1).value:
            raise EngineInstallError("cleanup_busy")
        owned = True
        try:
            info = _DirectoryInformation()
            if (not api.GetFileInformationByHandle(handle, ctypes.byref(info))
                    or info.attributes & (0x10 | 0x400) or info.links != 1):
                raise EngineInstallError("cleanup_changed")
            fd = msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY
                                      | getattr(os, "O_NOINHERIT", 0))
            owned = False
            with os.fdopen(fd, "rb") as stream:
                size = os.fstat(stream.fileno()).st_size
                if size != expected.get("size_bytes") or size > MAX_FILE_BYTES:
                    raise EngineInstallError("cleanup_changed")
                digest = hashlib.file_digest(stream, "sha256").hexdigest()
                if {"size_bytes": size, "sha256": digest} != expected:
                    raise EngineInstallError("cleanup_changed")
                disposition = wintypes.BOOL(True)
                if not api.SetFileInformationByHandle(handle, 4, ctypes.byref(disposition),
                                                       ctypes.sizeof(disposition)):
                    raise EngineInstallError("cleanup_busy")
        finally:
            if owned:
                api.CloseHandle(handle)


def file_record(path, *, cancel=None, pins=None):
    with ExitStack() as local:
        stack = pins if pins is not None else local
        stream = stack.enter_context(_read_pin(path, snapshot_file=True))
        before = os.fstat(stream.fileno())
        if not plain(before) or not 0 <= before.st_size <= MAX_FILE_BYTES:
            raise EngineInstallError("file_limit")
        digest, total = hashlib.sha256(), 0
        while chunk := stream.read(CHUNK_BYTES):
            guard(cancel)
            total += len(chunk)
            if total > MAX_FILE_BYTES:
                raise EngineInstallError("file_limit")
            digest.update(chunk)
        after = os.fstat(stream.fileno())
        def identity(s):
            return s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns
        if total != before.st_size or identity(before) != identity(after):
            raise EngineInstallError("changed_file")
        return {"size_bytes": total, "sha256": digest.hexdigest()}


def scan_tree(root, *, cancel=None, pins=None):
    """Bound names before hashing and reject all Windows aliases and special nodes."""
    files, directories, nodes, total = {}, [], {}, 0
    with ExitStack() as local:
        stack = pins if pins is not None else local
        stack.enter_context(_pin_cache(root))
        pending = [(root, "")]
        while pending:
            directory, prefix = pending.pop()
            if directory != root:
                stack.enter_context(_pin_directory(directory))
            with os.scandir(directory) as children:
                for child in children:
                    guard(cancel)
                    name = safe_relative(f"{prefix}/{child.name}" if prefix else child.name)
                    key = alias(name)
                    if key in nodes or len(nodes) >= MAX_ENTRIES:
                        raise EngineInstallError("tree_limit_or_alias")
                    nodes[key] = name
                    info = child.stat(follow_symlinks=False)
                    path = directory / child.name
                    if plain(info, directory=True):
                        directories.append(name)
                        pending.append((path, name))
                    elif stat.S_ISREG(info.st_mode) and not getattr(info, "st_file_attributes", 0) & 0x400:
                        record = file_record(path, cancel=cancel, pins=pins)
                        total += record["size_bytes"]
                        if total > MAX_TREE_BYTES:
                            raise EngineInstallError("tree_limit")
                        files[name] = record
                    else:
                        raise EngineInstallError("unsafe_path")
    return {"files": files, "directories": sorted(directories)}


def validate_tree_record(value):
    if not isinstance(value, dict) or set(value) != {"files", "directories"}:
        raise EngineInstallError("invalid_receipt")
    files, directories = value["files"], value["directories"]
    if not isinstance(files, dict) or not isinstance(directories, list):
        raise EngineInstallError("invalid_receipt")
    if not files or len(files) + len(directories) > MAX_ENTRIES:
        raise EngineInstallError("receipt_limit")
    nodes, total = {}, 0
    for name, directory in [*((x, True) for x in directories), *((x, False) for x in files)]:
        safe_relative(name)
        key = alias(name)
        if key in nodes:
            raise EngineInstallError("invalid_receipt")
        nodes[key] = (name, directory)
    for name in (*directories, *files):
        parts = name.split("/")
        for index in range(1, len(parts)):
            parent = "/".join(parts[:index])
            if nodes.get(alias(parent)) != (parent, True):
                raise EngineInstallError("invalid_receipt")
    for record in files.values():
        if (not isinstance(record, dict) or set(record) != {"size_bytes", "sha256"}
                or type(record["size_bytes"]) is not int
                or not 0 <= record["size_bytes"] <= MAX_FILE_BYTES
                or not isinstance(record["sha256"], str)
                or _HEX.fullmatch(record["sha256"]) is None):
            raise EngineInstallError("invalid_receipt")
        total += record["size_bytes"]
    if total > MAX_TREE_BYTES or directories != sorted(directories):
        raise EngineInstallError("invalid_receipt")
    return value


@dataclass(frozen=True)
class InstalledFile:
    path: str
    size_bytes: int
    sha256: str
    component_id: str


@dataclass(frozen=True)
class EngineInstallation:
    root: Path
    plan_digest: str
    files: tuple[InstalledFile, ...]
    receipt: dict


class _ProofGate:
    def __init__(self, root):
        self.root = root
        self.owner = _create_writer(root / "proof")

    def close(self):
        self.owner.close()


class EngineInstallStore:
    def __init__(self, data_root, *, archive_runner=None, proof_disk_probe=None):
        root = Path(data_root)
        if (not root.is_absolute() or root == Path(root.anchor) or ".." in root.parts
                or root.resolve() != root or any(p.endswith((".", " ")) for p in root.parts[1:])):
            raise EngineInstallError("unsafe_path")
        self.data_root = root
        self.root = root / ".engines"
        self.archive_runner = archive_runner
        self.proof_disk_probe = proof_disk_probe

    def path(self, relative):
        return self.root / safe_relative(relative)

    def plan_path(self, plan):
        if not isinstance(plan.digest, str) or _HEX.fullmatch(plan.digest) is None:
            raise EngineInstallError("invalid_plan")
        return self.path(f"installations/{plan.digest}")

    @contextmanager
    def locked(self, *, recover=False, cancel=None):
        with pin_mutable(self.root, create=True):
            with ExitStack() as writers:
                with _operation_exclusion(self.root, cancel=cancel) as exclusion:
                    if recover:
                        _recover_markers(self.root, exclusion, cancel=cancel)
                    self._assert_recovery_idle()
                    writers.enter_context(writer_lock(self.root / "install"))
                    self._assert_recovery_idle()
                    guard(cancel)
                yield

    def _assert_recovery_idle(self):
        if any(_marker_exists(self.root / name) for name in (
                "proof.lock", "proof.lock.recovery", "install.lock.recovery")):
            raise StorageError("LOCK_BUSY")

    def recover_locks(self, *, cancel=None):
        """Explicit dead-writer recovery only; no plan, tree or operation replay."""
        with pin_mutable(self.root, create=True):
            with _operation_exclusion(self.root, cancel=cancel) as exclusion:
                _recover_markers(self.root, exclusion, cancel=cancel)
                self._assert_recovery_idle()
                guard(cancel)

    def write_json(self, path, value, *, replace=False, expected=None):
        path = Path(path)
        raw = json_bytes(value)
        with pin_mutable(path.parent, create=True):
            if replace:
                _finish_json_transaction(path)
                transaction = path.with_name(path.name + ".transaction")
                with open_write(path, update=True) as output:
                    output.seek(0)
                    before = output.read(MAX_JSON_BYTES + 1)
                    prior = _decode_json(before)
                    if before != json_bytes(prior) or expected is not None and before != json_bytes(expected):
                        raise EngineInstallError("metadata_changed")
                    pending = json_bytes({"version": 1, "before": prior, "after": value})
                    with open_write(transaction) as record:
                        record.write(pending)
                    output.seek(0)
                    output.truncate()
                    output.write(raw)
                delete_owned(transaction, _bytes_record(pending))
            else:
                transaction = path.with_name(path.name + ".transaction")
                pending = json_bytes({"version": 1, "before": None, "after": value})
                if transaction.exists():
                    with open_write(transaction, update=True) as intent:
                        intent.seek(0)
                        existing = intent.read(MAX_JSON_BYTES + 1)
                        if not pending.startswith(existing):
                            raise EngineInstallError("metadata_changed")
                        intent.seek(0, os.SEEK_END)
                        intent.write(pending[len(existing):])
                    _finish_json_transaction(path)
                    return
                with open_write(transaction) as intent:
                    intent.write(pending)
                with open_write(path) as stream:
                    stream.write(raw)
                delete_owned(transaction, _bytes_record(pending))

    def new_stage(self, plan, component):
        stage = self.path(f"staging/{plan.digest}/{component.sha256}-{uuid.uuid4().hex}")
        with pin_mutable(stage.parent, create=True):
            stage.mkdir()
        return stage

    def finish_json(self, path):
        with pin_mutable(Path(path).parent):
            _finish_json_transaction(Path(path))

    def _receipt(self, plan, *, pins=None, cancel=None):
        if pins is None:
            with ExitStack() as local:
                return self._receipt(plan, pins=local, cancel=cancel)
        from .engine_plan import validate_engine_plan
        validate_engine_plan(plan)
        if not plan.ready:
            return None
        directory = self.plan_path(plan)
        receipt_path = directory / "receipt.json"
        if not json_exists(receipt_path):
            return None
        if receipt_path.exists():
            pins.enter_context(_read_pin(receipt_path, snapshot_file=True))
        transaction = receipt_path.with_name(receipt_path.name + ".transaction")
        if transaction.exists():
            pins.enter_context(_read_pin(transaction, snapshot_file=True))
        receipt = read_json(receipt_path)
        fields = {"schema_version", "plan_digest", "manifest_digest", "engine", "variant",
                  "licenses", "components", "tree"}
        if (not isinstance(receipt, dict) or set(receipt) != fields
                or receipt["schema_version"] != 1 or type(receipt["schema_version"]) is not int
                or receipt["plan_digest"] != plan.digest
                or receipt["manifest_digest"] != plan.manifest_digest
                or receipt["engine"] != plan.engine or receipt["variant"] != plan.variant
                or receipt["licenses"] != sorted(license.key for license in plan.licenses)):
            raise EngineInstallError("invalid_receipt")
        from .engine_install import archive_kind, component_source, raw_destination
        expected = {c.id: component_source(c) for c in plan.components}
        components = receipt["components"]
        if not isinstance(components, dict) or set(components) != set(expected):
            raise EngineInstallError("invalid_receipt")
        owners = {}
        for identifier, component in components.items():
            if (not isinstance(component, dict) or set(component) != {"source", "files"}
                    or component["source"] != expected[identifier]
                    or not isinstance(component["files"], list) or not component["files"]):
                raise EngineInstallError("invalid_receipt")
            for name in component["files"]:
                safe_relative(name)
                if name in owners or not (name == expected[identifier]["destination"]
                        or name.startswith(expected[identifier]["destination"] + "/")):
                    raise EngineInstallError("invalid_receipt")
                owners[name] = identifier
        tree = validate_tree_record(receipt["tree"])
        if set(owners) != set(tree["files"]):
            raise EngineInstallError("invalid_receipt")
        from .engine_archive import (verify_zip_content, verify_seven_content,
            EngineArchiveExtractor, AdmittedExtractor, _with_directories)
        derived_directories = set()
        for component in plan.components:
            expected_source = {"sha256": component.sha256, "size_bytes": component.size_bytes}
            kind = archive_kind(component)
            source = None
            if component.bundled:
                from .engine_resources import read_bundled_component
                read_bundled_component(component, cancel=cancel)
            elif component.id not in plan.local_model_ids:
                source = self.path(f"downloads/{component.sha256}.blob")
                with _pin_cache(source.parent):
                    if file_record(source, cancel=cancel, pins=pins) != expected_source:
                        raise EngineInstallError("download_changed")
            # Local raw models are matched to the reviewed pin below and
            # hashed from the owned tree when its read pins are acquired.
            component_tree = {name: tree["files"][name]
                              for name in components[component.id]["files"]}
            if kind == "zip":
                derived = verify_zip_content(source, component_tree, prefix=component.destination,
                                             unwrap=True, cancel=cancel)
                derived_directories.update(derived["directories"])
            elif kind is None:
                if component_tree != {raw_destination(component): expected_source}:
                    raise EngineInstallError("archive_provenance_changed")
                derived_directories.update(_with_directories(component_tree)["directories"])
            else:
                tools = [tool for tool in plan.components if tool.kind == "extractor"
                         and archive_kind(tool) is None]
                if len(tools) != 1:
                    raise EngineInstallError("admitted_extractor_required")
                tool = tools[0]
                tool_path = self.path(f"downloads/{tool.sha256}.blob")
                if file_record(tool_path, cancel=cancel, pins=pins) != {
                        "sha256": tool.sha256, "size_bytes": tool.size_bytes}:
                    raise EngineInstallError("extractor_changed")
                gate = _ProofGate(self.root)
                stage = self.path(f"proofs/{plan.digest}/{uuid.uuid4().hex}")
                try:
                    with pin_mutable(stage.parent, create=True):
                        stage.mkdir()
                except BaseException:
                    gate.close()
                    raise
                extractor = EngineArchiveExtractor(runner=self.archive_runner,
                    extractor=AdmittedExtractor(tool_path, tool.sha256, tool.size_bytes),
                    disk_probe=self.proof_disk_probe)
                derived = verify_seven_content(source, component_tree,
                    prefix=component.destination, stage=stage, gate=gate,
                    extractor=extractor, cancel=cancel)
                derived_directories.update(derived["directories"])
        if sorted(derived_directories) != tree["directories"]:
            raise EngineInstallError("archive_provenance_changed")
        if scan_tree(directory / "tree", cancel=cancel, pins=pins) != tree:
            raise EngineInstallError("installation_changed")
        files = tuple(InstalledFile(name, entry["size_bytes"], entry["sha256"], owners[name])
                      for name, entry in sorted(tree["files"].items()))
        return EngineInstallation(directory / "tree", plan.digest, files, receipt)

    def inspect(self, plan, *, cancel=None):
        with self.locked():
            return self._receipt(plan, cancel=cancel)

    def selected_plan(self, engine, variant=None, *, manifest=None, cancel=None):
        """Lookup a canonical selection; inspect/admit separately proves its bytes."""
        return self._pointer_plan(engine, variant, manifest=manifest, pending=False, cancel=cancel)

    def pending_plan(self, engine, variant=None, *, manifest=None, cancel=None):
        """Explicit interrupted-plan lookup preserves its original review identity."""
        return self._pointer_plan(engine, variant, manifest=manifest, pending=True, cancel=cancel)

    def _pointer_plan(self, engine, variant, *, manifest, pending, cancel):
        from .engine_plan import plan_from_wire
        if engine not in ("comfyui", "sdcpp", "bge"):
            raise EngineInstallError("invalid_engine")
        path = self.path(f"{'pending' if pending else 'selected'}-{engine}.json")
        with self.locked():
            guard(cancel)
            if not json_exists(path):
                return None
            try:
                value = read_json(path)
            except (ValueError, EngineInstallError):
                if not path.exists():
                    # A partial initial intent has no committed selection. Keep
                    # its bytes; a newly consented exact-prefix retry may finish it.
                    return None
                raise
            if (not isinstance(value, dict) or set(value) != {"schema_version", "plan"}
                    or type(value["schema_version"]) is not int or value["schema_version"] != 1):
                raise EngineInstallError("selection_changed")
            plan = plan_from_wire(value["plan"])
            if plan.engine != engine or variant is not None and plan.variant != variant:
                raise EngineInstallError("selection_changed")
            if manifest is not None:
                from .engine_plan import build_engine_plan
                current = {component.id: component for component in manifest.components}
                expected = build_engine_plan(manifest, engine, plan.hardware, variant=plan.variant,
                                             local_model_ids=plan.local_model_ids,
                                             cached_component_ids=plan.cached_component_ids)
                if (plan.manifest_digest != manifest.digest or expected != plan
                        or any(current.get(component.id) != component for component in plan.components)):
                    raise EngineInstallError("catalog_changed")
            if not pending and not json_exists(self.plan_path(plan) / "receipt.json"):
                raise EngineInstallError("not_installed")
            return plan

    @contextmanager
    def admit(self, plan, *, cancel=None):
        """Retain exact admitted bytes and runtime lease through owned child exit."""
        with self.locked(), ExitStack() as pins:
            installation = self._receipt(plan, pins=pins, cancel=cancel)
            if installation is None:
                raise EngineInstallError("not_installed")
            yield installation
