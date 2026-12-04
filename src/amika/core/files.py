"""Bounded reads, atomic writes, and conservative cross-process writer locks."""

from contextlib import contextmanager
import ctypes
from ctypes import wintypes
import json
import os
from pathlib import Path
import time
import uuid

_DEFAULT_REPLACE_WAIT = .15


class StorageError(RuntimeError):
    def __init__(self, code="STORAGE", *, operation=None, os_error=None):
        self.code = code
        self.operation = (operation if type(operation) is str and operation in
                          ("mkdir", "open", "write", "flush", "fsync", "close", "replace", "read", "lock") else None)
        self.os_code = None
        if isinstance(os_error, OSError):
            for label, attribute in (("Windows", "winerror"), ("OS", "errno")):
                value = getattr(os_error, attribute, None)
                if type(value) is int and 0 <= value <= 0xFFFFFFFF:
                    self.os_code = (label, value)
                    break
        super().__init__({"STORAGE": "Application storage is unavailable.",
                          "LOCK_BUSY": "Another writer is active. Wait and retry.",
                          "LOCK_UNKNOWN": "Lock ownership cannot be verified. Preserve the lock and stop all writers.",
                          "TOO_LARGE": "Stored data exceeds the size limit."}[code])


def read_bounded(path: Path, limit: int) -> bytes | None:
    try:
        with Path(path).open("rb") as stream:
            result = stream.read(limit + 1)
        if len(result) > limit:
            raise StorageError("TOO_LARGE")
        return result
    except FileNotFoundError:
        return None
    except OSError as error:
        raise StorageError(operation="read", os_error=error) from None


def _replace(temporary, path, *, sharing_wait=_DEFAULT_REPLACE_WAIT):
    """Retry the same durable file after brief Windows delete-sharing locks."""
    started = time.monotonic()
    while True:
        try:
            os.replace(temporary, path)
            return
        except OSError as error:
            code = getattr(error, "winerror", None)
            if os.name != "nt" or code not in (5, 32, 33):
                raise
            wait = _DEFAULT_REPLACE_WAIT if code == 5 else sharing_wait
            remaining = started + wait - time.monotonic()
            if remaining <= 0:
                raise
            time.sleep(min(.02, remaining))


def atomic_write(path: Path, contents: bytes, *, sharing_wait=_DEFAULT_REPLACE_WAIT):
    path = Path(path)
    temporary = path.with_name(path.name + ".tmp-" + uuid.uuid4().hex)
    operation = "mkdir"
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        operation = "open"
        with temporary.open("xb") as stream:
            operation = "write"
            stream.write(contents)
            operation = "flush"
            stream.flush()
            operation = "fsync"
            os.fsync(stream.fileno())
            operation = "close"
        operation = "replace"
        _replace(temporary, path, sharing_wait=sharing_wait)
    except OSError as error:
        raise StorageError(operation=operation, os_error=error) from None
    finally:
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            pass


@contextmanager
def writer_lock(path: Path):
    """Never reclaim an uncertain lock; users must stop writers before recovery."""
    lock = Path(path).with_name(Path(path).name + ".lock")
    recovery = lock.with_name(lock.name + ".recovery")
    token = json.dumps({"format": 1, "pid": os.getpid(), "token": uuid.uuid4().hex}).encode("ascii")
    try:
        lock.parent.mkdir(parents=True, exist_ok=True)
        if recovery.exists():
            raise StorageError("LOCK_BUSY")
        with lock.open("xb") as stream:
            stream.write(token)
            stream.flush()
            os.fsync(stream.fileno())
    except FileExistsError:
        raise StorageError("LOCK_BUSY") from None
    except OSError as error:
        raise StorageError(operation="lock", os_error=error) from None
    try:
        if recovery.exists():
            raise StorageError("LOCK_BUSY")
        yield
    finally:
        try:
            if lock.read_bytes() == token:
                lock.unlink()
        except OSError:
            pass


def _process_is_dead(pid):
    if type(pid) is not int or not 0 < pid < 2**32:
        raise StorageError("LOCK_UNKNOWN")
    if os.name == "nt":
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        kernel32.WaitForSingleObject.restype = wintypes.DWORD
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL
        handle = kernel32.OpenProcess(0x100000, False, pid)  # SYNCHRONIZE, read-only
        if not handle:
            if ctypes.get_last_error() == 87:  # No such PID
                return True
            raise StorageError("LOCK_UNKNOWN")
        try:
            state = kernel32.WaitForSingleObject(handle, 0)
            if state == 0:
                return True
            if state == 258:
                return False
            raise StorageError("LOCK_UNKNOWN")
        finally:
            kernel32.CloseHandle(handle)
    if Path("/proc").is_dir():
        return not Path(f"/proc/{pid}").exists()
    raise StorageError("LOCK_UNKNOWN")


def recover_writer_lock(path: Path):
    """Explicit recovery removes only a verifiably dead writer's unchanged lock."""
    lock = Path(path).with_name(Path(path).name + ".lock")
    recovery = lock.with_name(lock.name + ".recovery")
    before = read_bounded(lock, 1024)
    if before is None:
        return
    try:
        owner = json.loads(before)
        if type(owner) is not dict or set(owner) != {"format", "pid", "token"} or owner["format"] != 1 or not isinstance(owner["token"], str) or len(owner["token"]) != 32:
            raise ValueError()
    except (ValueError, KeyError, TypeError):
        raise StorageError("LOCK_UNKNOWN") from None
    if not _process_is_dead(owner["pid"]):
        raise StorageError("LOCK_BUSY")
    token = uuid.uuid4().hex.encode("ascii")
    try:
        with recovery.open("xb") as stream:
            stream.write(token)
    except FileExistsError:
        raise StorageError("LOCK_BUSY") from None
    except OSError:
        raise StorageError() from None
    try:
        if read_bounded(lock, 1024) != before or not _process_is_dead(owner["pid"]):
            raise StorageError("LOCK_UNKNOWN")
        lock.unlink()
    finally:
        try:
            if recovery.read_bytes() == token:
                recovery.unlink()
        except OSError:
            pass
