"""Bounded archive preflight and owned extraction; no system extractor search."""

from contextlib import ExitStack
from dataclasses import dataclass, field
import ctypes
import hashlib
import os
from pathlib import Path
import re
import shutil
import stat
import struct
import threading
import zipfile

from amika.avatar.snapshot import _read_pin
from .engine_store import (CHUNK_BYTES, MAX_ENTRIES, MAX_FILE_BYTES, MAX_TREE_BYTES,
    EngineInstallError, alias, file_record, guard, open_write, safe_relative, scan_tree,
    pin_mutable as _pin_cache, delete_owned)
from amika.avatar.physics import _directory_api, _DirectoryInformation

MAX_CENTRAL_BYTES = 32 * 1024**2
MAX_EXPANSION_RATIO = 1000
PROOF_DISK_RESERVE_BYTES = 128 * 1024**2
_proof_owners = {}
_proof_lock = threading.Lock()
_directory_handles = {}


@dataclass
class DirectoryDeleteHandle:
    api: object
    handle: object
    disposed: bool = False

    def retry_cleanup(self):
        if self.handle is None:
            return True
        if not self.api.CloseHandle(self.handle):
            with _proof_lock:
                _directory_handles[id(self)] = self
            return False
        self.handle = None
        with _proof_lock:
            _directory_handles.pop(id(self), None)
        return True


def directory_identity(path):
    with _pin_cache(Path(path)):
        info = Path(path).stat(follow_symlinks=False)
        return info.st_dev, info.st_ino


def delete_empty_owned(path, identity):
    """Remove one empty directory through the same exclusive verified handle."""
    path = Path(path)
    with _pin_cache(path.parent):
        if os.name != "nt":
            if directory_identity(path) != identity:
                raise EngineInstallError("cleanup_changed")
            path.rmdir()
            return
        from ctypes import wintypes
        api = _directory_api()
        api.SetFileInformationByHandle.argtypes = [wintypes.HANDLE, ctypes.c_int,
                                                   wintypes.LPVOID, wintypes.DWORD]
        api.SetFileInformationByHandle.restype = wintypes.BOOL
        handle = api.CreateFileW(str(path), 0x10000 | 0x1 | 0x80, 0, None, 3,
                                 0x00200000 | 0x02000000, None)
        if handle is None or handle == ctypes.c_void_p(-1).value:
            raise EngineInstallError("cleanup_busy")
        owner = DirectoryDeleteHandle(api, handle)
        try:
            info = _DirectoryInformation()
            if (not api.GetFileInformationByHandle(handle, ctypes.byref(info))
                    or not info.attributes & 0x10 or info.attributes & 0x400
                    or (info.volume, (info.index_high << 32) | info.index_low) != identity):
                raise EngineInstallError("cleanup_changed")
            disposition = ctypes.c_ubyte(1)
            if not api.SetFileInformationByHandle(handle, 4, ctypes.byref(disposition),
                                                   ctypes.sizeof(disposition)):
                raise EngineInstallError("cleanup_busy")
            owner.disposed = True
        finally:
            if not owner.retry_cleanup():
                raise EngineInstallError("directory_handle_cleanup", retained_owners=(owner,))


@dataclass
class ArchiveOwnership:
    root: Path
    files: dict = field(default_factory=dict)
    directories: set = field(default_factory=set)
    root_identity: tuple | None = None
    directory_identities: dict = field(default_factory=dict)
    pending_handles: list = field(default_factory=list)
    deleted_directories: set = field(default_factory=set)
    root_deleted: bool = False
    deleting_name: str | None = None

    def __post_init__(self):
        if self.root_identity is None:
            self.root_identity = directory_identity(self.root)

    def remember_tree(self, tree):
        if directory_identity(self.root) != self.root_identity:
            raise EngineInstallError("archive_stage_changed")
        self.files = dict(tree["files"])
        self.directories = set(tree["directories"])
        self.directory_identities = {name: directory_identity(self.root / name)
                                     for name in self.directories}

    def retry_cleanup(self):
        """Remove only still-identical owned files and subsequently empty nodes."""
        try:
            for handle in tuple(self.pending_handles):
                if not handle.retry_cleanup():
                    return False
                self.pending_handles.remove(handle)
            if self.root_deleted:
                return True
            for name in self.deleted_directories:
                self.directories.discard(name)
                self.directory_identities.pop(name, None)
            self.deleted_directories.clear()
            with _pin_cache(self.root):
                if directory_identity(self.root) != self.root_identity:
                    return False
                current = scan_tree(self.root)
                if (current["files"] != self.files
                        or set(current["directories"]) != self.directories):
                    return False
                if any(directory_identity(self.root / name) != identity
                       for name, identity in self.directory_identities.items()):
                    return False
                for name, expected in tuple(self.files.items()):
                    path = self.root / name
                    with _pin_cache(path.parent):
                        delete_owned(path, expected)
                        self.files.pop(name)
                for name in sorted(self.directories, key=lambda x: (-x.count("/"), x)):
                    if directory_identity(self.root / name) != self.directory_identities.get(name):
                        return False
                    self.deleting_name = name
                    delete_empty_owned(self.root / name, self.directory_identities[name])
                    self.directories.remove(name)
                    self.directory_identities.pop(name, None)
            self.deleting_name = None
            delete_empty_owned(self.root, self.root_identity)
            return True
        except EngineInstallError as error:
            for handle in error.retained_owners:
                if isinstance(handle, DirectoryDeleteHandle):
                    self.pending_handles.append(handle)
                    if handle.disposed:
                        if self.deleting_name is None:
                            self.root_deleted = True
                        else:
                            self.deleted_directories.add(self.deleting_name)
            return False
        except (OSError, RuntimeError, ValueError):
            return False


def _zip_bounds(stream):
    stream.seek(0, os.SEEK_END)
    length = stream.tell()
    stream.seek(max(0, length - 65557))
    tail = stream.read(65557)
    index = tail.rfind(b"PK\x05\x06")
    if index < 0 or index + 22 > len(tail):
        raise EngineInstallError("archive_directory")
    disk, start_disk, disk_count, count, size, offset, comment = struct.unpack_from(
        "<HHHHIIH", tail, index + 4)
    if (disk or start_disk or disk_count != count or count in (0, 65535)
            or count > MAX_ENTRIES or size > MAX_CENTRAL_BYTES
            or offset + size != length - len(tail) + index
            or index + 22 + comment != len(tail)):
        # ZIP64/multipart archives require a separately reviewed decoder.
        raise EngineInstallError("archive_directory")
    return offset


def _register(nodes, name, directory):
    parts = name.split("/")
    for index in range(1, len(parts) + 1):
        prefix = "/".join(parts[:index])
        key = alias(prefix)
        is_directory = directory or index < len(parts)
        previous = nodes.get(key)
        explicit = index == len(parts)
        if previous and (previous[0] != prefix or previous[1] != is_directory
                         or explicit and previous[2]):
            raise EngineInstallError("archive_alias")
        nodes[key] = (prefix, is_directory, explicit or bool(previous and previous[2]))
        if len(nodes) > MAX_ENTRIES:
            raise EngineInstallError("archive_entries")


def zip_members(archive):
    """Return strict archive names/sizes without allocating member contents."""
    with _pin_cache(Path(archive).parent), _read_pin(Path(archive), snapshot_file=True) as stream:
        offset = _zip_bounds(stream)
        # ZipInfo normalizes Windows backslashes on this host. Admit the original
        # central-directory bytes first so normalization cannot erase an alias.
        stream.seek(offset)
        central_bytes, entries_count = 0, 0
        while True:
            header = stream.read(46)
            if header.startswith(b"PK\x05\x06"):
                break
            if len(header) != 46 or not header.startswith(b"PK\x01\x02"):
                raise EngineInstallError("archive_directory")
            name_length, extra_length, comment_length = struct.unpack_from("<HHH", header, 28)
            raw_name = stream.read(name_length)
            if len(raw_name) != name_length or b"\\" in raw_name or b"\0" in raw_name:
                raise EngineInstallError("unsafe_path")
            stream.seek(extra_length + comment_length, os.SEEK_CUR)
            central_bytes += 46 + name_length + extra_length + comment_length
            entries_count += 1
            if central_bytes > MAX_CENTRAL_BYTES or entries_count > MAX_ENTRIES:
                raise EngineInstallError("archive_directory")
        with zipfile.ZipFile(stream) as source:
            nodes, entries, total = {}, [], 0
            for entry in source.infolist():
                directory = entry.is_dir()
                name = safe_relative(entry.filename[:-1] if directory else entry.filename)
                _register(nodes, name, directory)
                mode = (entry.external_attr >> 16) & 0xF000
                if (entry.flag_bits & 1 or mode not in (0, stat.S_IFREG, stat.S_IFDIR)
                        or bool(mode == stat.S_IFDIR) != directory and mode != 0
                        or entry.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)
                        or not 0 <= entry.file_size <= MAX_FILE_BYTES
                        or entry.header_offset < 0 or entry.header_offset >= offset
                        or directory and entry.file_size
                        or entry.file_size > max(CHUNK_BYTES, entry.compress_size * MAX_EXPANSION_RATIO)):
                    raise EngineInstallError("archive_member")
                total += entry.file_size
                if total > MAX_TREE_BYTES:
                    raise EngineInstallError("archive_size")
                entries.append((name, directory, entry.file_size))
            if not any(not directory for _, directory, _ in entries):
                raise EngineInstallError("archive_empty")
            return tuple(entries)


def verify_zip_content(archive, expected, *, prefix="", unwrap=False, cancel=None):
    """Bind admitted installed file hashes directly to the pinned original ZIP."""
    members = zip_members(archive)
    wrapper = _wrapper(members) if unwrap else ""
    found = {}
    with _pin_cache(Path(archive).parent), _read_pin(Path(archive), snapshot_file=True) as stream:
        with zipfile.ZipFile(stream) as source:
            for name, directory, size in members:
                guard(cancel)
                if directory:
                    continue
                mapped = name[len(wrapper):] if wrapper else name
                mapped = f"{prefix}/{mapped}" if prefix else mapped
                digest, total = hashlib.sha256(), 0
                with source.open(name) as member:
                    while chunk := member.read(CHUNK_BYTES):
                        guard(cancel)
                        total += len(chunk)
                        if total > size:
                            raise EngineInstallError("archive_size")
                        digest.update(chunk)
                if total != size:
                    raise EngineInstallError("archive_size")
                found[mapped] = {"size_bytes": total, "sha256": digest.hexdigest()}
    if found != expected:
        raise EngineInstallError("archive_provenance_changed")
    directories = set()
    for name, directory, _ in members:
        if directory:
            if wrapper and name == wrapper[:-1]:
                continue
            mapped = name[len(wrapper):] if wrapper else name
            directories.add(f"{prefix}/{mapped}" if prefix else mapped)
    return _with_directories(found, directories)


def _with_directories(files, directories=()):
    result = set(directories)
    for name in (*files, *result):
        parts = name.split("/")
        for index in range(1, len(parts)):
            result.add("/".join(parts[:index]))
    return {"files": files, "directories": sorted(result)}


def mapped_archive_tree(tree, *, prefix, unwrap=True):
    roots = {name.split("/")[0] for name in (*tree["files"], *tree["directories"])}
    wrapper = next(iter(roots)) + "/" if unwrap and len(roots) == 1 and all(
        "/" in name for name in tree["files"]) else ""
    files, directories = {}, set()
    for name, record in tree["files"].items():
        relative = name[len(wrapper):] if wrapper else name
        files[safe_relative(f"{prefix}/{relative}" if prefix else relative)] = record
    for name in tree["directories"]:
        if wrapper and name == wrapper[:-1]:
            continue
        relative = name[len(wrapper):] if wrapper else name
        directories.add(safe_relative(f"{prefix}/{relative}" if prefix else relative))
    return _with_directories(files, directories)


@dataclass
class ProofOwnership:
    """Retain the durable store fence until process exit and exact proof cleanup."""
    stage: Path
    stage_identity: tuple
    gate: object
    archive_owner: ArchiveOwnership | None = None
    process_owners: tuple = ()
    stage_handles: list = field(default_factory=list)
    stage_deleted: bool = False

    def retain(self):
        with _proof_lock:
            _proof_owners[id(self)] = self

    def retry_cleanup(self):
        try:
            for owner in self.process_owners:
                if getattr(owner, "cleanup_pending", False) and not owner.stop(.5):
                    return False
                if getattr(owner, "cleanup_pending", False):
                    return False
            if self.archive_owner is not None and not self.archive_owner.retry_cleanup():
                return False
            self.archive_owner = None
            for handle in tuple(self.stage_handles):
                if not handle.retry_cleanup():
                    return False
                self.stage_handles.remove(handle)
            if self.stage.exists():
                if self.stage_deleted:
                    return False
                if directory_identity(self.stage) != self.stage_identity:
                    return False
                delete_empty_owned(self.stage, self.stage_identity)
            self.gate.close()
            with _proof_lock:
                _proof_owners.pop(id(self), None)
            return True
        except EngineInstallError as error:
            for handle in error.retained_owners:
                if isinstance(handle, DirectoryDeleteHandle):
                    self.stage_handles.append(handle)
                    self.stage_deleted |= handle.disposed
            return False
        except (OSError, RuntimeError, ValueError):
            return False


def verify_seven_content(archive, expected, *, prefix, stage, gate, extractor,
                         cancel=None):
    """Rederive content from pinned7z source through a separately pinned tool."""
    owner = ProofOwnership(Path(stage), directory_identity(stage), gate)
    try:
        _, archive_owner = extractor.extract(archive, Path(stage) / "tree",
            archive_kind="7z", cancel=cancel)
        owner.archive_owner = archive_owner
        derived = mapped_archive_tree({'files': archive_owner.files,
                                       'directories': archive_owner.directories}, prefix=prefix)
        guard(cancel)
        if derived["files"] != expected:
            raise EngineInstallError("archive_provenance_changed")
        if not owner.retry_cleanup():
            owner.retain()
            raise EngineInstallError("proof_cleanup", retained_owners=(owner,))
        return derived
    except BaseException as error:
        retained = getattr(error, "retained_owners", ())
        for resource in retained:
            if isinstance(resource, ArchiveOwnership):
                owner.archive_owner = resource
        owner.process_owners = tuple(resource for resource in retained
                                     if hasattr(resource, "cleanup_pending") and hasattr(resource, "stop"))
        if not owner.retry_cleanup():
            owner.retain()
            raise EngineInstallError(getattr(error, "code", "proof_failed"),
                                     retained_owners=(owner,)) from error
        raise


def _wrapper(members):
    roots = {name.split("/")[0] for name, _, _ in members}
    if len(roots) == 1 and all(directory or "/" in name for name, directory, _ in members):
        return next(iter(roots)) + "/"
    return ""


@dataclass(frozen=True)
class AdmittedExtractor:
    path: Path
    sha256: str
    size_bytes: int


class EngineArchiveExtractor:
    def __init__(self, *, runner=None, extractor=None, disk_probe=None):
        self.runner = runner
        self.extractor = extractor
        self.disk_probe = disk_probe or _disk_free

    def extract(self, archive, destination, *, archive_kind="zip", cancel=None,
                on_progress=None):
        destination = Path(destination)
        with _pin_cache(destination.parent, create=True):
            if destination.exists():
                raise EngineInstallError("archive_stage_exists")
            destination.mkdir()
        owner = ArchiveOwnership(destination)
        try:
            if archive_kind == "zip":
                self._zip(Path(archive), destination, owner, cancel)
                owner.remember_tree(scan_tree(destination, cancel=cancel))
            elif archive_kind == "7z":
                self._seven(Path(archive), destination, owner, cancel)
            else:
                raise EngineInstallError("unsupported_archive")
            return destination, owner
        except BaseException as error:
            if not owner.retry_cleanup():
                retained = (*getattr(error, "retained_owners", ()), owner)
                raise EngineInstallError(getattr(error, "code", "archive_failed"),
                                         retained_owners=retained) from error
            raise

    def _zip(self, archive, destination, owner, cancel):
        members = zip_members(archive)
        with _pin_cache(destination), _pin_cache(archive.parent), _read_pin(
                archive, snapshot_file=True) as stream, zipfile.ZipFile(stream) as source:
            for name, directory, size in members:
                guard(cancel)
                path = destination / name
                parts = name.split("/")[:-1] if not directory else name.split("/")
                for index in range(1, len(parts) + 1):
                    dirname = "/".join(parts[:index])
                    with _pin_cache((destination / dirname).parent):
                        (destination / dirname).mkdir(exist_ok=True)
                    owner.directories.add(dirname)
                    owner.directory_identities[dirname] = directory_identity(destination / dirname)
                if directory:
                    continue
                digest, total = hashlib.sha256(), 0
                with source.open(name) as member, open_write(path) as output:
                    try:
                        while chunk := member.read(CHUNK_BYTES):
                            guard(cancel)
                            total += len(chunk)
                            if total > size:
                                raise EngineInstallError("archive_size")
                            output.write(chunk)
                            digest.update(chunk)
                    finally:
                        owner.files[name] = {"size_bytes": total, "sha256": digest.hexdigest()}
                if total != size:
                    raise EngineInstallError("archive_size")

    def _seven(self, archive, destination, owner, cancel):
        selected = self.extractor
        if not isinstance(selected, AdmittedExtractor):
            raise EngineInstallError("admitted_extractor_required")
        from .engine_process import ProcessCommand, run_owned_command
        runner = self.runner or run_owned_command
        resources = ExitStack()
        try:
            resources.enter_context(_pin_cache(selected.path.parent))
            if file_record(selected.path, pins=resources) != {
                    "sha256": selected.sha256, "size_bytes": selected.size_bytes}:
                raise EngineInstallError("extractor_changed")
            resources.enter_context(_pin_cache(archive.parent))
            resources.enter_context(_read_pin(archive, snapshot_file=True))
            resources.enter_context(_pin_cache(destination))
            system_root = os.environ.get("SystemRoot", r"C:\Windows")
            environment = {"SystemRoot": system_root, "WINDIR": system_root,
                           "PATH": str(Path(system_root) / "System32"),
                           "TEMP": str(destination), "TMP": str(destination)}
            command = ProcessCommand(selected.path, ("l", "-slt", "-sccUTF-8", str(archive)),
                                     destination, environment)
            result = runner(command, timeout_seconds=60, cancel=cancel,
                            max_output_bytes=MAX_CENTRAL_BYTES)
            if result.exit_code:
                raise EngineInstallError("archive_listing")
            listing = result.stdout.decode("utf-8", errors="strict")
            members = parse_seven_listing(listing)
            free_bytes = self.disk_probe(destination)
            required_bytes = sum(size for _, _, size in members) + PROOF_DISK_RESERVE_BYTES
            if type(free_bytes) is not int or free_bytes < required_bytes:
                raise EngineInstallError("insufficient_proof_disk")
            guard(cancel)
            command = ProcessCommand(selected.path,
                ("x", "-y", "-aos", "-sccUTF-8", f"-o{destination}", str(archive)),
                destination, environment)
            result = runner(command, timeout_seconds=1800, cancel=cancel,
                            max_output_bytes=1024 * 1024, retained_resources=(resources,))
            resources = None  # The runner retains pins until every descendant exits.
            if result.exit_code:
                raise EngineInstallError("archive_extract")
            tree = scan_tree(destination, cancel=cancel)
            expected_files = {name: size for name, directory, size in members if not directory}
            expected_dirs = set()
            for name, directory, _ in members:
                parts = name.split("/")
                for index in range(1, len(parts) + (1 if directory else 0)):
                    expected_dirs.add("/".join(parts[:index]))
            if ({name: item["size_bytes"] for name, item in tree["files"].items()} != expected_files
                    or set(tree["directories"]) != expected_dirs):
                raise EngineInstallError("archive_tree_changed")
            owner.remember_tree(tree)
        except BaseException as error:
            process_owner = getattr(error, "owner", None)
            if process_owner is not None and getattr(process_owner, "cleanup_pending", False):
                if resources is not None:
                    process_owner.retain_resource(resources)
                    resources = None
                raise EngineInstallError("archive_process_cleanup",
                                         retained_owners=(process_owner, owner)) from error
            raise
        finally:
            if resources is not None:
                resources.close()


def parse_seven_listing(listing):
    if not isinstance(listing, str) or len(listing.encode("utf-8")) > MAX_CENTRAL_BYTES:
        raise EngineInstallError("archive_listing")
    normalized = listing.replace("\r\n", "\n")
    split = normalized.split("----------\n", 1)
    if len(split) != 2:
        raise EngineInstallError("archive_listing")
    nodes, members, total = {}, [], 0
    for block in split[1].strip().split("\n\n"):
        fields = {}
        for line in block.splitlines():
            if " = " not in line:
                raise EngineInstallError("archive_listing")
            key, value = line.split(" = ", 1)
            if key in fields:
                raise EngineInstallError("archive_listing")
            fields[key] = value
        if (not fields.get("Path") or "Symbolic Link" in fields or "Hard Link" in fields
                or fields.get("Encrypted", "-") != "-"
                or fields.get("Folder", "-") not in ("+", "-")
                or not re.fullmatch(r"[0-9]+", fields.get("Size", ""))
                or re.search(r"(?:^|\s)l[rwx-]{9}", fields.get("Attributes", ""))):
            raise EngineInstallError("archive_listing")
        name = safe_relative(fields["Path"].replace("\\", "/"))
        directory = fields.get("Folder") == "+" or fields.get("Attributes", "").startswith("D")
        size = int(fields["Size"])
        if size > MAX_FILE_BYTES or directory and size:
            raise EngineInstallError("archive_size")
        _register(nodes, name, directory)
        total += size
        if total > MAX_TREE_BYTES:
            raise EngineInstallError("archive_size")
        members.append((name, directory, size))
    if not any(not directory for _, directory, _ in members):
        raise EngineInstallError("archive_empty")
    return tuple(members)


def _disk_free(directory):
    directory = Path(directory)
    while not directory.exists():
        directory = directory.parent
    return shutil.disk_usage(directory).free
