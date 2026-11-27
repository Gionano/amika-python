"""Authenticated, conservative recovery of a dead owner's private snapshots.

Only an explicitly supplied cache is examined. Journals precede snapshot mkdir,
contain no selected asset paths, and survive partial staging. Windows deletion
handles fence replacement and concurrent recovery; unknown data remains intact.
Filesystem calls belong to an owned file worker, never an interactive Qt slot.
"""

from contextlib import ExitStack, contextmanager
import ctypes
from ctypes import wintypes
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import struct

from amika.settings.secrets import dpapi
from .model import ModelValidationError
from .physics import _DirectoryInformation, _pin_cache
from .snapshot import MAX_FILE_BYTES, MAX_FILES, _admit_lease, asset_names


MAX_JOURNAL_BYTES = 4 * 1024 * 1024
MAX_FRAME_BYTES = 256 * 1024
MAX_ROOT_ENTRIES = 1024
MAX_RECOVERY_RECORDS = 64
_MAGIC = b"AMIKA-AVATAR-OWNER\x00\x02"
_DIRECTORY = re.compile(r"amika-avatar-[0-9a-f]{32}")
_HASH = re.compile(r"[0-9a-f]{64}")
_transform = dpapi
_journal_cache = None


class RecoveryError(RuntimeError):
    """Safe bounded status, without paths or lower-level diagnostics."""

    def __init__(self, code="recovery_failed"):
        self.code = code
        super().__init__(code)


@dataclass(frozen=True)
class OwnerIdentity:
    pid: int
    created: int


@dataclass(frozen=True)
class RecoveryReport:
    scanned: int = 0
    recovered: int = 0
    live: int = 0
    preserved: int = 0
    failed: int = 0
    removed_files: int = 0


def _owner(owner):
    if (not isinstance(owner, OwnerIdentity) or type(owner.pid) is not int
            or not 0 < owner.pid < 2**32 or type(owner.created) is not int
            or not 0 < owner.created < 2**64):
        raise RecoveryError("owner_unknown")
    return owner


def _api():
    if os.name != "nt":
        raise RecoveryError("unsupported_platform")
    api = ctypes.WinDLL("kernel32", use_last_error=True)
    api.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    api.OpenProcess.restype = wintypes.HANDLE
    api.GetProcessTimes.argtypes = [wintypes.HANDLE, *([ctypes.POINTER(wintypes.FILETIME)] * 4)]
    api.GetProcessTimes.restype = wintypes.BOOL
    api.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    api.WaitForSingleObject.restype = wintypes.DWORD
    api.CloseHandle.argtypes = [wintypes.HANDLE]
    api.CloseHandle.restype = wintypes.BOOL
    api.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
        ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    api.CreateFileW.restype = wintypes.HANDLE
    api.GetFileInformationByHandle.argtypes = [wintypes.HANDLE,
        ctypes.POINTER(_DirectoryInformation)]
    api.GetFileInformationByHandle.restype = wintypes.BOOL
    api.ReadFile.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p]
    api.ReadFile.restype = wintypes.BOOL
    api.SetFileInformationByHandle.argtypes = [wintypes.HANDLE, ctypes.c_int,
        ctypes.c_void_p, wintypes.DWORD]
    api.SetFileInformationByHandle.restype = wintypes.BOOL
    api.SetFilePointerEx.argtypes = [wintypes.HANDLE, ctypes.c_longlong,
        ctypes.POINTER(ctypes.c_longlong), wintypes.DWORD]
    api.SetFilePointerEx.restype = wintypes.BOOL
    api.WriteFile.argtypes = api.ReadFile.argtypes
    api.WriteFile.restype = wintypes.BOOL
    api.SetEndOfFile.argtypes = [wintypes.HANDLE]
    api.SetEndOfFile.restype = wintypes.BOOL
    api.FlushFileBuffers.argtypes = [wintypes.HANDLE]
    api.FlushFileBuffers.restype = wintypes.BOOL
    api.GetFinalPathNameByHandleW.argtypes = [wintypes.HANDLE, wintypes.LPWSTR,
        wintypes.DWORD, wintypes.DWORD]
    api.GetFinalPathNameByHandleW.restype = wintypes.DWORD
    return api


def _created(api, handle):
    created, exited, kernel, user = (wintypes.FILETIME() for _ in range(4))
    if not api.GetProcessTimes(handle, ctypes.byref(created), ctypes.byref(exited),
                               ctypes.byref(kernel), ctypes.byref(user)):
        raise RecoveryError("owner_unknown")
    return (created.dwHighDateTime << 32) | created.dwLowDateTime


def process_identity(pid=None):
    """Capture a live primary owner by PID and creation time, avoiding PID reuse."""
    pid = os.getpid() if pid is None else pid
    if type(pid) is not int or not 0 < pid < 2**32:
        raise RecoveryError("owner_unknown")
    api = _api()
    handle = api.OpenProcess(0x100000 | 0x1000, False, pid)
    if not handle:
        raise RecoveryError("owner_unknown")
    try:
        result = OwnerIdentity(pid, _created(api, handle))
        if api.WaitForSingleObject(handle, 0) != 258:
            raise RecoveryError("owner_unknown")
        return _owner(result)
    finally:
        if not api.CloseHandle(handle):
            raise RecoveryError("owner_unknown")


def _owner_state(owner):
    """Return live/dead/unknown; access denial never authorizes recovery."""
    _owner(owner)
    api = _api()
    handle = api.OpenProcess(0x100000 | 0x1000, False, owner.pid)
    if not handle:
        return "dead" if ctypes.get_last_error() == 87 else "unknown"
    result = "unknown"
    try:
        created = _created(api, handle)
        if created != owner.created:
            result = "dead"
        else:
            state = api.WaitForSingleObject(handle, 0)
            result = {0: "dead", 258: "live"}.get(state, "unknown")
    except RecoveryError:
        pass
    finally:
        if not api.CloseHandle(handle):
            result = "unknown"
    return result


def _root(path):
    root = Path(path)
    if not root.is_absolute() or ".." in root.parts:
        raise RecoveryError("unsafe_cache")
    return root


def _root_tag(root):
    return hashlib.sha256(root.as_posix().casefold().encode("utf-8")).hexdigest()


def _lease(lease):
    try:
        _admit_lease(lease)
    except (ModelValidationError, AttributeError, TypeError, ValueError):
        raise RecoveryError("unsafe_snapshot") from None
    root, directory = _root(lease._cache_root), lease._directory
    if (directory.parent != root or lease.descriptor.path.parent != directory
            or lease.descriptor.path.name != "snapshot.model3.json"
            or tuple(path.name for path in lease.descriptor.references) != asset_names(lease)
            or any(path.parent != directory for path in lease.descriptor.references)):
        raise RecoveryError("unsafe_snapshot")
    return root, directory.name, lease.known_files


def _journal(name):
    if not isinstance(name, str) or _DIRECTORY.fullmatch(name) is None:
        raise RecoveryError("unsafe_snapshot")
    return name + ".owner"


def _pairs(items):
    value = {}
    for key, item in items:
        if key in value:
            raise ValueError()
        value[key] = item
    return value


def _record(root, name, names, owner, directory_id=None, files=None):
    return {"kind": "amika-avatar-owner", "version": 1, "root": _root_tag(root),
            "directory": name, "nonce": name[13:],
            "owner": {"pid": owner.pid, "created": owner.created}, "known_files": list(names),
            "directory_id": list(directory_id) if directory_id is not None else None,
            "files": {key: list(identity) for key, identity in (files or {}).items()}}


def _frame(value):
    plain = json.dumps(value, ensure_ascii=True,
                       allow_nan=False, separators=(",", ":"), sort_keys=True).encode("ascii")
    contents = _transform("protect", plain)
    if not 1 <= len(contents) <= MAX_FRAME_BYTES:
        raise RecoveryError("untrusted_journal")
    return struct.pack("<I", len(contents)) + contents


def _encode_record(root, name, names, owner, directory_id=None, files=None):
    return _MAGIC + _frame(_record(root, name, names, owner, directory_id, files))


def _plain_frame(ciphertext):
    plain = _transform("unprotect", ciphertext)
    if not 1 <= len(plain) <= MAX_FRAME_BYTES:
        raise ValueError()
    return json.loads(plain, object_pairs_hook=_pairs,
                      parse_constant=lambda _: (_ for _ in ()).throw(ValueError()))


def _decode_journal(contents, root, journal_name):
    """Keep complete authenticated claims when the final append was interrupted."""
    global _journal_cache
    if not 1 <= len(contents) <= MAX_JOURNAL_BYTES or not contents.startswith(_MAGIC):
        raise RecoveryError("untrusted_journal")
    offset, previous, data, sequence = len(_MAGIC), None, None, 0
    try:
        cached = _journal_cache
        if (cached is not None and cached[0] == (root, journal_name, _transform)
                and contents.startswith(cached[1])):
            # Reuse only an exactly matching authenticated byte prefix. A
            # changed byte forces full verification; size/timestamps alone
            # never authorize cache reuse. One bounded entry avoids repeatedly
            # unprotecting all earlier claims during large model staging.
            (name, names, owner, directory_id, files), offset, previous, sequence = cached[2:]
            data = _record(root, name, names, owner, directory_id, files)
        while offset < len(contents):
            if len(contents) - offset < 4:
                break
            size = struct.unpack_from("<I", contents, offset)[0]
            if not 1 <= size <= MAX_FRAME_BYTES:
                raise ValueError()
            end = offset + 4 + size
            if end > len(contents):
                break
            frame = contents[offset:end]
            value = _plain_frame(frame[4:])
            if data is None:
                data = value
            else:
                if (type(value) is not dict or set(value) != {
                        "kind", "sequence", "previous", "claim", "identity"}
                        or value["kind"] != "amika-avatar-claim"
                        or type(value["sequence"]) is not int or value["sequence"] != sequence
                        or value["previous"] != previous):
                    raise ValueError()
                identity = list(_identity(value["identity"]))
                claim = value["claim"]
                if claim is None:
                    if data["directory_id"] is not None or data["files"]:
                        raise ValueError()
                    data["directory_id"] = identity
                else:
                    if (not isinstance(claim, str) or claim not in data["known_files"]
                            or data["directory_id"] is None or claim in data["files"]
                            or identity[0] != data["directory_id"][0]):
                        raise ValueError()
                    data["files"][claim] = identity
            previous = hashlib.sha256(frame).hexdigest()
            sequence += 1
            if sequence > MAX_FILES + 5:
                raise ValueError()
            offset = end
        if data is None:
            raise ValueError()
        state = _admit_record(data, root, journal_name)
        _journal_cache = ((root, journal_name, _transform), contents[:offset],
                          state, offset, previous, sequence)
        return (*state[:-1], dict(state[-1])), offset, previous, sequence
    except RecoveryError:
        raise
    except Exception:
        raise RecoveryError("untrusted_journal") from None


def _decode(contents, root, journal_name):
    return _decode_journal(contents, root, journal_name)[0]


def _admit_record(data, root, journal_name):
    try:
        if (type(data) is not dict or set(data) != {"kind", "version", "root", "directory",
                "nonce", "owner", "known_files", "directory_id", "files"}
                or data["kind"] != "amika-avatar-owner"
                or type(data["version"]) is not int or data["version"] != 1
                or not isinstance(data["root"], str) or _HASH.fullmatch(data["root"]) is None
                or data["root"] != _root_tag(root) or _journal(data["directory"]) != journal_name
                or data["nonce"] != data["directory"][13:]
                or type(data["owner"]) is not dict or set(data["owner"]) != {"pid", "created"}
                or type(data["known_files"]) is not list):
            raise ValueError()
        owner = _owner(OwnerIdentity(**data["owner"]))
        directory_id = None if data["directory_id"] is None else _identity(data["directory_id"])
        names = tuple(data["known_files"])
        # Reuse the pure known-file ownership rules without importing private
        # metadata, source paths, or trusted final hash manifests from disk.
        from .model import ModelDescriptor
        from .snapshot import SnapshotLease
        directory = root / data["directory"]
        descriptor = ModelDescriptor(directory / "snapshot.model3.json", (), (), (), (), (), "{}")
        lease = SnapshotLease(descriptor, (), directory, root, names)
        lease.descriptor = ModelDescriptor(descriptor.path,
            tuple(directory / name for name in asset_names(lease)), (), (), (), (), "{}")
        _lease(lease)
        if (type(data["files"]) is not dict or not set(data["files"]) <= set(names)
                or (directory_id is None and data["files"])):
            raise ValueError()
        files = {name: _identity(identity) for name, identity in data["files"].items()}
        if directory_id is not None and any(identity[0] != directory_id[0] for identity in files.values()):
            raise ValueError()
        return data["directory"], names, owner, directory_id, files
    except RecoveryError:
        raise
    except Exception:
        raise RecoveryError("untrusted_journal") from None


def _append_claim(marker, root, journal_name, claim, identity):
    _, offset, previous, sequence = _decode_journal(
        marker.read(MAX_JOURNAL_BYTES), root, journal_name)
    frame = _frame({"kind": "amika-avatar-claim", "sequence": sequence,
                    "previous": previous, "claim": claim, "identity": list(identity)})
    marker.append(frame, offset)


def _identity(value):
    if (type(value) not in (list, tuple) or len(value) != 3
            or any(type(item) is not int for item in value)
            or not 0 <= value[0] < 2**32 or not 0 <= value[1] < 2**64
            or not 0 < value[2] < 2**64):
        raise RecoveryError("untrusted_journal")
    return tuple(value)


class _Node:
    """A Windows deletion handle pins one admitted file/directory identity."""

    def __init__(self, api, handle, size, identity):
        self.api, self.handle, self.size, self.identity = api, handle, size, identity

    def read(self, limit):
        if self.size > limit:
            raise RecoveryError("untrusted_journal")
        if not self.api.SetFilePointerEx(self.handle, 0, None, 0):
            raise RecoveryError()
        contents = bytearray()
        while len(contents) < self.size:
            count = min(65536, self.size - len(contents))
            buffer, read = ctypes.create_string_buffer(count), wintypes.DWORD()
            if not self.api.ReadFile(self.handle, buffer, count, ctypes.byref(read), None):
                raise RecoveryError()
            if not 0 < read.value <= count:
                raise RecoveryError()
            contents.extend(buffer.raw[:read.value])
        return bytes(contents)

    def append(self, contents, offset, *, limit=MAX_JOURNAL_BYTES):
        if not contents or not 0 < offset <= self.size:
            raise RecoveryError("untrusted_journal")
        if offset + len(contents) > limit:
            raise RecoveryError("untrusted_journal")
        if not self.api.SetFilePointerEx(self.handle, offset, None, 0):
            raise RecoveryError()
        # Only an incomplete suffix is removed; the last complete authenticated
        # registration/claim remains intact even if the next append is torn.
        if offset < self.size and not self.api.SetEndOfFile(self.handle):
            raise RecoveryError()
        written_total = 0
        while written_total < len(contents):
            data = contents[written_total:written_total + 65536]
            buffer, written = ctypes.create_string_buffer(data), wintypes.DWORD()
            if not self.api.WriteFile(self.handle, buffer, len(data), ctypes.byref(written), None):
                raise RecoveryError()
            if not 0 < written.value <= len(data):
                raise RecoveryError()
            written_total += written.value
        if not self.api.FlushFileBuffers(self.handle):
            raise RecoveryError()
        self.size = offset + len(contents)

    def delete(self):
        disposition = ctypes.c_ubyte(1)  # FILE_DISPOSITION_INFO.DeleteFile BOOLEAN
        if not self.api.SetFileInformationByHandle(self.handle, 4, ctypes.byref(disposition),
                                                   ctypes.sizeof(disposition)):
            raise RecoveryError()


@contextmanager
def _node(path, *, directory=False, exclusive=False, limit=MAX_FILE_BYTES,
          writable=False, deletable=True):
    api = _api()
    access = (0x10000 if deletable else 0) | (0x1 | 0x80 if directory else 0x80000000)
    if writable:
        access |= 0x40000000
    flags = 0x00200000 | (0x02000000 if directory else 0)
    handle = api.CreateFileW(str(path), access, 0 if exclusive else 0x1, None, 3, flags, None)
    if handle is None or handle == ctypes.c_void_p(-1).value:
        error = ctypes.get_last_error()
        if error in (2, 3):
            raise FileNotFoundError()
        raise RecoveryError("node_busy")
    try:
        info = _DirectoryInformation()
        if not api.GetFileInformationByHandle(handle, ctypes.byref(info)):
            raise RecoveryError()
        size = (info.size_high << 32) | info.size_low
        if (bool(info.attributes & 0x10) != directory or info.attributes & 0x400
                or (not directory and (info.links != 1 or size > limit))):
            raise RecoveryError("unsafe_snapshot")
        identity = (info.volume, (info.index_high << 32) | info.index_low,
                    (info.created.dwHighDateTime << 32) | info.created.dwLowDateTime)
        yield _Node(api, handle, size, identity)
    finally:
        if not api.CloseHandle(handle):
            raise RecoveryError("close_failed")


def register_snapshot_owner(lease, owner):
    """Durably authenticate known cleanup names before staging may create files."""
    root, name, names = _lease(lease)
    owner = _owner(owner)
    if _owner_state(owner) != "live":
        raise RecoveryError("owner_unknown")
    try:
        contents = _encode_record(root, name, names, owner)
        with _pin_cache(root, create=True):
            try:
                with _node(root / name, directory=True, deletable=False):
                    raise RecoveryError("snapshot_exists")
            except FileNotFoundError:
                pass
            with (root / _journal(name)).open("xb") as stream:
                stream.write(contents)
                stream.flush()
                os.fsync(stream.fileno())
    except RecoveryError:
        raise
    except Exception:
        raise RecoveryError() from None


def claim_snapshot_directory(lease, owner):
    """Bind the exclusive new directory before the staging worker writes assets."""
    root, name, names = _lease(lease)
    owner = _owner(owner)
    try:
        with _pin_cache(root):
            with _node(root / _journal(name), exclusive=True, writable=True,
                       limit=MAX_JOURNAL_BYTES) as marker:
                actual_name, actual_names, actual_owner, directory_id, files = _decode(
                    marker.read(MAX_JOURNAL_BYTES), root, _journal(name))
                if ((actual_name, actual_names, actual_owner) != (name, names, owner)
                        or _owner_state(owner) != "live"):
                    raise RecoveryError("owner_mismatch")
                with _node(root / name, directory=True, deletable=False) as directory:
                    if directory_id is not None:
                        if directory_id != directory.identity:
                            raise RecoveryError("unsafe_snapshot")
                        return True
                    with os.scandir(root / name) as entries:
                        if next(entries, None) is not None:
                            raise RecoveryError("unsafe_snapshot")
                    _append_claim(marker, root, _journal(name), None, directory.identity)
                    return True
    except FileNotFoundError:
        return False
    except RecoveryError:
        raise
    except Exception:
        raise RecoveryError() from None


def _empty_output_identity(output, expected):
    """Bind an exclusive empty output handle to its expected native path."""
    try:
        import msvcrt
        api = _api()
        handle = msvcrt.get_osfhandle(output.fileno())
        info = _DirectoryInformation()
        if (not api.GetFileInformationByHandle(handle, ctypes.byref(info))
                or info.attributes & (0x10 | 0x400) or info.links != 1
                or info.size_high or info.size_low):
            raise RecoveryError("unsafe_snapshot")
        size = api.GetFinalPathNameByHandleW(handle, None, 0, 0)
        if not 1 <= size <= 32768:
            raise RecoveryError("unsafe_snapshot")
        buffer = ctypes.create_unicode_buffer(size + 1)
        actual = api.GetFinalPathNameByHandleW(handle, buffer, len(buffer), 0)
        if not 0 < actual < len(buffer):
            raise RecoveryError("unsafe_snapshot")
        path = buffer.value
        if path.startswith("\\\\?\\UNC\\"):
            path = "\\\\" + path[8:]
        elif path.startswith("\\\\?\\"):
            path = path[4:]
        if Path(path) != expected:
            raise RecoveryError("unsafe_snapshot")
        return _identity((info.volume, (info.index_high << 32) | info.index_low,
            (info.created.dwHighDateTime << 32) | info.created.dwLowDateTime))
    except RecoveryError:
        raise
    except Exception:
        raise RecoveryError() from None


def claim_snapshot_file(lease, filename, output, owner):
    """Authenticate the new empty output handle before the first asset byte."""
    root, name, names = _lease(lease)
    owner = _owner(owner)
    if filename not in names:
        raise RecoveryError("unsafe_snapshot")
    try:
        identity = _empty_output_identity(output, root / name / filename)
        with _pin_cache(root):
            with _node(root / _journal(name), exclusive=True, writable=True,
                       limit=MAX_JOURNAL_BYTES) as marker:
                actual_name, actual_names, actual_owner, directory_id, files = _decode(
                    marker.read(MAX_JOURNAL_BYTES), root, _journal(name))
                if ((actual_name, actual_names, actual_owner) != (name, names, owner)
                        or _owner_state(owner) != "live" or directory_id is None):
                    raise RecoveryError("owner_mismatch")
                with _node(root / name, directory=True, deletable=False) as directory:
                    if directory.identity != directory_id or identity[0] != directory_id[0]:
                        raise RecoveryError("unsafe_snapshot")
                    previous = files.get(filename)
                    if previous is not None:
                        if previous != identity:
                            raise RecoveryError("unsafe_snapshot")
                        return True
                    _append_claim(marker, root, _journal(name), filename, identity)
                    return True
    except RecoveryError:
        raise
    except Exception:
        raise RecoveryError() from None


def assert_snapshot_owner(lease, owner):
    """Authorize live lease cleanup; absent journals permit explicit legacy leases."""
    root, name, names = _lease(lease)
    owner = _owner(owner)
    try:
        with _pin_cache(root):
            with _node(root / _journal(name), exclusive=True, limit=MAX_JOURNAL_BYTES) as marker:
                actual_name, actual_names, actual_owner, directory_id, _ = _decode(
                    marker.read(MAX_JOURNAL_BYTES), root, _journal(name))
                if ((actual_name, actual_names, actual_owner) != (name, names, owner)
                        or _owner_state(owner) != "live"):
                    raise RecoveryError("owner_mismatch")
                try:
                    with _node(root / name, directory=True, deletable=False) as directory:
                        if directory_id is not None and directory_id != directory.identity:
                            raise RecoveryError("unsafe_snapshot")
                except FileNotFoundError:
                    pass
                return True
    except FileNotFoundError:
        return False
    except RecoveryError:
        raise
    except Exception:
        raise RecoveryError() from None


def unregister_snapshot_owner(lease, owner=None):
    """Remove an unchanged authenticated marker only after its directory is gone."""
    root, name, names = _lease(lease)
    if owner is not None:
        owner = _owner(owner)
    try:
        with _pin_cache(root):
            with _node(root / _journal(name), exclusive=True, limit=MAX_JOURNAL_BYTES) as marker:
                actual_name, actual_names, actual_owner, _, _ = _decode(
                    marker.read(MAX_JOURNAL_BYTES), root, _journal(name))
                if (actual_name, actual_names) != (name, names):
                    raise RecoveryError("owner_mismatch")
                if owner is not None:
                    if actual_owner != owner:
                        raise RecoveryError("owner_mismatch")
                elif _owner_state(actual_owner) != "dead":
                    raise RecoveryError("owner_mismatch")
                try:
                    with _node(root / name, directory=True):
                        raise RecoveryError("snapshot_remaining")
                except FileNotFoundError:
                    pass
                marker.delete()
                return True
    except FileNotFoundError:
        return False
    except RecoveryError:
        raise
    except Exception:
        raise RecoveryError() from None


def cleanup_owned_snapshot(lease, owner):
    """Fence journal authorization through ordinary cleanup and marker removal."""
    root, name, names = _lease(lease)
    owner = _owner(owner)
    try:
        with _pin_cache(root):
            try:
                with _node(root / _journal(name), exclusive=True, limit=MAX_JOURNAL_BYTES) as marker:
                    actual_name, actual_names, actual_owner, directory_id, files = _decode(
                        marker.read(MAX_JOURNAL_BYTES), root, _journal(name))
                    if ((actual_name, actual_names, actual_owner) != (name, names, owner)
                            or _owner_state(owner) != "live"):
                        raise RecoveryError("owner_mismatch")
                    succeeded, _ = _delete_directory(
                        root, name, names, directory_id, files, owner, "live")
                    if not succeeded:
                        return False
                    marker.delete()
                    lease._directory = None
                    return True
            except FileNotFoundError:
                return _missing_marker_cleanup(lease, root, name)
    except FileNotFoundError:
        # The pinned ancestry is absent; no snapshot can still occupy this root.
        lease._directory = None
        return True
    except RecoveryError:
        raise
    except Exception:
        raise RecoveryError() from None


def _missing_marker_cleanup(lease, root, name):
    if not getattr(lease, "journal_required", False):
        return lease._close_local()
    try:
        with _node(root / name, directory=True, deletable=False):
            return False
    except FileNotFoundError:
        lease._directory = None
        return True


def _delete_directory(root, name, names, directory_id, claims, owner, required_state):
    """Pin and pre-admit the entire flat catalogue before deleting any node."""
    entered = False
    try:
        with _node(root / name, directory=True) as directory:
            entered = True
            if directory_id is not None and directory_id != directory.identity:
                return False, 0
            contents = []
            with os.scandir(root / name) as entries:
                for entry in entries:
                    contents.append(entry.name)
                    if len(contents) > MAX_FILES + 3 or entry.name not in names:
                        return False, 0
            # Before the directory identity is published, an interrupted mkdir
            # can leave an empty node. Unclaimed nodes with data are untrusted.
            if directory_id is None and contents:
                return False, 0
            with ExitStack() as pins:
                files = []
                for filename in contents:
                    node = pins.enter_context(_node(root / name / filename))
                    expected = claims.get(filename)
                    if ((expected is not None and node.identity != expected)
                            or (expected is None and node.size != 0)):
                        return False, 0
                    files.append(node)
                if _owner_state(owner) != required_state:
                    return False, 0
                for node in files:
                    node.delete()
                removed = len(files)
            directory.delete()
        return True, removed
    except FileNotFoundError:
        return (False, 0) if entered else (True, 0)


def _recover_record(root, journal_name):
    with _node(root / journal_name, exclusive=True, limit=MAX_JOURNAL_BYTES) as marker:
        name, names, owner, directory_id, files = _decode(
            marker.read(MAX_JOURNAL_BYTES), root, journal_name)
        state = _owner_state(owner)
        if state == "live":
            return "live", 0
        if state != "dead":
            return "preserved", 0
        succeeded, removed = _delete_directory(
            root, name, names, directory_id, files, owner, "dead")
        if not succeeded:
            return "preserved", 0
        marker.delete()
        return "recovered", removed


def recover_snapshots(cache_root):
    """Inspect only this cache; keep live/unknown owners and untrusted data."""
    root = _root(cache_root)
    counts = {name: 0 for name in RecoveryReport.__dataclass_fields__}
    try:
        with _pin_cache(root):
            entries = []
            with os.scandir(root) as iterator:
                for entry in iterator:
                    entries.append(entry.name)
                    if len(entries) > MAX_ROOT_ENTRIES:
                        raise RecoveryError("recovery_limit")
            journals = [name for name in entries if name.startswith("amika-avatar-")
                        and name.endswith(".owner")]
            linked = {name[:-6] for name in journals}
            counts["preserved"] = sum(name not in journals and name not in linked for name in entries)
            for journal in journals[:MAX_RECOVERY_RECORDS]:
                counts["scanned"] += 1
                try:
                    outcome, removed = _recover_record(root, journal)
                    counts[outcome] += 1
                    counts["removed_files"] += removed
                except FileNotFoundError:
                    counts["preserved"] += 1
                except RecoveryError as error:
                    if error.code in ("untrusted_journal", "unsafe_snapshot", "node_busy",
                                      "owner_unknown", "owner_mismatch"):
                        counts["preserved"] += 1
                    else:
                        counts["failed"] += 1
                except Exception:
                    counts["failed"] += 1
            if len(journals) > MAX_RECOVERY_RECORDS:
                counts["preserved"] += len(journals) - MAX_RECOVERY_RECORDS
                counts["failed"] += 1
    except FileNotFoundError:
        return RecoveryReport()
    except RecoveryError:
        raise
    except Exception:
        raise RecoveryError() from None
    return RecoveryReport(**counts)
