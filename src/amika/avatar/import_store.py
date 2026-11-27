"""Bounded, explicit avatar imports; native rendering has its own admission gate.

Permanent imports retain unchanged vendor metadata and physics. They never use
the renderer's disposable snapshot names or publish an active avatar selection.
Filesystem operations in this module belong to an owned background worker.
"""

from collections import Counter
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, field
import hashlib
import io
import json
import os
from pathlib import Path, PurePosixPath, PureWindowsPath
import re
import stat
import struct
import unicodedata
import uuid
import zipfile

from .import_recovery import ImportJournal
from .model import ModelValidationError, validate_model
from .physics import _pin_cache, _pin_directory
from .recovery import RecoveryError
from .snapshot import (
    CHUNK_BYTES, MAX_FILES, MAX_FILE_BYTES, MAX_TOTAL_BYTES, MAX_JSON_BYTES,
    MAX_IMAGE_HEADER, MAX_TOTAL_TEXTURE_PIXELS, _check_texture, _identity,
    _json_pairs, _nonfinite, _read_pin, _slots,
)


MAX_ENTRIES = 8192
MAX_CANDIDATES = 64
MAX_DEPTH = 32
MAX_PATH_BYTES = 1024
MAX_CENTRAL_BYTES = 4 * 1024 * 1024
MAX_ARCHIVE_BYTES = MAX_TOTAL_BYTES + MAX_CENTRAL_BYTES
RECEIPT_NAME = "receipt.json"
BACKUP_NAME = "original-model3.json"
_RESERVED = re.compile(r"(?:CON|PRN|AUX|NUL|COM[1-9¹²³]|LPT[1-9¹²³])", re.I)


class AvatarImportError(ModelValidationError):
    def __init__(self, code="invalid_source", *, retained_owners=()):
        self.code = code
        self.retained_owners = tuple(retained_owners)
        super().__init__({
            "cancelled": "Avatar import was cancelled.",
            "invalid_source": "The selected folder or ZIP is unsafe or exceeds import limits.",
            "invalid_model": "The selected avatar is invalid or incomplete.",
            "storage": "Avatar import storage is unavailable.",
            "cleanup": "Avatar import cleanup is incomplete. Preserve its owned files and retry cleanup.",
        }[code])


def _guard(cancelled):
    if cancelled is not None and cancelled.is_set():
        raise AvatarImportError("cancelled")


def _absolute(value):
    try:
        if not isinstance(value, (str, os.PathLike)):
            raise ValueError()
        text = os.fspath(value)
        path = Path(text)
        if (not isinstance(text, str) or not text or "\0" in text
                or len(text.encode("utf-8")) > 32768 or not path.is_absolute()
                or path == Path(path.anchor) or ".." in path.parts
                or any(part.endswith((".", " ")) for part in path.parts[1:])):
            raise ValueError()
        # Resolving a path first would erase an explicitly selected reparse node.
        if path.resolve() != path:
            raise ValueError()
        return path
    except (ValueError, TypeError, UnicodeError, OSError):
        raise AvatarImportError() from None


def _relative(value, *, reference=False):
    if not isinstance(value, str) or not value:
        raise AvatarImportError()
    if reference:
        value = value.replace("\\", "/")
    windows = PureWindowsPath(value)
    if ("\\" in value or windows.drive or windows.is_absolute() or value.startswith("/")
            or len(value.encode("utf-8")) > MAX_PATH_BYTES):
        raise AvatarImportError()
    parts = value.split("/")
    if len(parts) > MAX_DEPTH:
        raise AvatarImportError()
    for part in parts:
        if (part in ("", ".", "..") or part.endswith((".", " "))
                or len(part.encode("utf-16-le")) > 510
                or any(ord(ch) < 32 or ch in '<>:"|?*' for ch in part)
                or _RESERVED.fullmatch(part.split(".")[0])):
            raise AvatarImportError()
    return "/".join(parts)


def _alias(name):
    return unicodedata.normalize("NFKC", name).casefold()


def _plain_info(info, *, directory=False):
    return (not getattr(info, "st_file_attributes", 0) & 0x400
            and (stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode))
            and (directory or info.st_nlink == 1))


@dataclass(frozen=True)
class _Entry:
    name: str
    size: int
    identity: tuple | None = None
    zip_info: object = None


def _register(nodes, name, directory):
    """Reject case/Unicode aliases, directory/file conflicts and duplicate nodes."""
    parts = name.split("/")
    for index in range(1, len(parts) + 1):
        prefix = "/".join(parts[:index])
        key = _alias(prefix)
        is_directory = directory or index < len(parts)
        existing = nodes.get(key)
        if existing is not None:
            old_name, old_directory, explicit = existing
            if (old_name != prefix or old_directory != is_directory
                    or index == len(parts) and explicit):
                raise AvatarImportError()
        nodes[key] = (prefix, is_directory,
                      index == len(parts) or bool(existing and existing[2]))


class _Folder:
    def __init__(self, source, cancelled):
        self.source, self.cancelled = source, cancelled
        self.entries = {}
        self.directories = {}
        self.used = set()

    def scan(self):
        nodes, pending, total_nodes = {}, [self.source], 0
        while pending:
            _guard(self.cancelled)
            directory = pending.pop()
            info = directory.lstat()
            if not _plain_info(info, directory=True):
                raise AvatarImportError()
            self.directories[directory] = (info.st_dev, info.st_ino)
            with _pin_cache(directory), os.scandir(directory) as children:
                for child in children:
                    _guard(self.cancelled)
                    total_nodes += 1
                    if total_nodes > MAX_ENTRIES:
                        raise AvatarImportError()
                    name = _relative(Path(child.path).relative_to(self.source).as_posix())
                    # Windows DirEntry.stat omits link counts and file identity.
                    # Obtain those from the path before recording copy ownership.
                    info = Path(child.path).lstat()
                    is_directory = stat.S_ISDIR(info.st_mode)
                    if not _plain_info(info, directory=is_directory):
                        raise AvatarImportError()
                    _register(nodes, name, is_directory)
                    if is_directory:
                        pending.append(Path(child.path))
                    else:
                        # Unselected ordinary files are not copied or parsed.
                        self.entries[name] = _Entry(name, info.st_size, _identity(info))

    @contextmanager
    def open(self, entry):
        path = self.source / entry.name
        with _pin_cache(path.parent), _read_pin(path, snapshot_file=True) as stream:
            info = os.fstat(stream.fileno())
            if _identity(info) != entry.identity:
                raise AvatarImportError()
            self.used.add(entry.name)
            yield stream
            if _identity(os.fstat(stream.fileno())) != entry.identity:
                raise AvatarImportError()

    def check(self):
        for path, expected in self.directories.items():
            _guard(self.cancelled)
            info = path.lstat()
            if not _plain_info(info, directory=True) or (info.st_dev, info.st_ino) != expected:
                raise AvatarImportError()
        for name in self.used:
            _guard(self.cancelled)
            info = (self.source / name).lstat()
            if not _plain_info(info) or _identity(info) != self.entries[name].identity:
                raise AvatarImportError()


def _zip_directory_bounds(stream):
    """Bound the central directory before ZipFile allocates its entry catalogue."""
    size = os.fstat(stream.fileno()).st_size
    if not 22 <= size <= MAX_ARCHIVE_BYTES:
        raise AvatarImportError()
    stream.seek(max(0, size - 65557))
    tail = stream.read(65557)
    offset = tail.rfind(b"PK\x05\x06")
    if offset < 0 or len(tail) - offset < 22:
        raise AvatarImportError()
    signature, disk, central_disk, disk_entries, count, central_size, central_at, comment = (
        struct.unpack("<4s4H2LH", tail[offset:offset + 22]))
    absolute_at = size - len(tail) + offset
    if (signature != b"PK\x05\x06" or disk or central_disk or disk_entries != count
            or not 1 <= count <= MAX_ENTRIES or central_size > MAX_CENTRAL_BYTES
            or central_at + central_size != absolute_at
            or len(tail) - offset != 22 + comment):
        raise AvatarImportError()
    stream.seek(0)


class _Archive:
    def __init__(self, source, cancelled, stream):
        self.source, self.cancelled, self.stream = source, cancelled, stream
        self.entries = {}
        self.before = _identity(os.fstat(stream.fileno()))
        _zip_directory_bounds(stream)
        self.archive = zipfile.ZipFile(stream)

    def scan(self):
        nodes, total = {}, 0
        infos = self.archive.infolist()
        if len(infos) > MAX_ENTRIES:
            raise AvatarImportError()
        for info in infos:
            _guard(self.cancelled)
            # ZipInfo normalizes separators and truncates NUL during parsing.
            # Admit its original central-directory name before that erases aliases.
            if info.orig_filename != info.filename:
                raise AvatarImportError()
            is_directory = info.is_dir()
            name = _relative(info.orig_filename[:-1] if is_directory else info.orig_filename)
            mode = info.external_attr >> 16
            node_type = stat.S_IFMT(mode)
            if (info.flag_bits & 1 or info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)
                    or info.external_attr & 0x400
                    or node_type not in (0, stat.S_IFREG, stat.S_IFDIR)
                    or node_type == stat.S_IFDIR and not is_directory
                    or node_type == stat.S_IFREG and is_directory
                    or is_directory and info.file_size != 0
                    or not 0 <= info.file_size <= MAX_FILE_BYTES
                    or not 0 <= info.compress_size <= MAX_ARCHIVE_BYTES
                    or info.file_size > max(1024 * 1024, info.compress_size * 200)):
                raise AvatarImportError()
            _register(nodes, name, is_directory)
            total += info.file_size
            if total > MAX_TOTAL_BYTES:
                raise AvatarImportError()
            if not is_directory:
                self.entries[name] = _Entry(name, info.file_size, zip_info=info)

    @contextmanager
    def open(self, entry):
        self.check()
        with self.archive.open(entry.zip_info) as stream:
            yield stream
        self.check()

    def check(self):
        _guard(self.cancelled)
        if _identity(os.fstat(self.stream.fileno())) != self.before:
            raise AvatarImportError()


@contextmanager
def _source(source, cancelled):
    path = _absolute(source)
    _guard(cancelled)
    info = path.lstat()
    with ExitStack() as pins:
        if _plain_info(info, directory=True):
            pins.enter_context(_pin_cache(path))
            container = _Folder(path, cancelled)
            kind = "folder"
        elif _plain_info(info) and path.suffix.lower() == ".zip":
            pins.enter_context(_pin_cache(path.parent))
            stream = pins.enter_context(_read_pin(path, snapshot_file=True))
            container = _Archive(path, cancelled, stream)
            pins.callback(container.archive.close)
            kind = "zip"
        else:
            raise AvatarImportError()
        container.scan()
        candidates = sorted(name for name in container.entries if name.endswith(".model3.json"))
        if not 1 <= len(candidates) <= MAX_CANDIDATES:
            raise AvatarImportError()
        yield container, kind, candidates


def discover_avatar(source, *, cancelled=None):
    """Inspect only one selected source; ambiguity always remains an explicit choice."""
    try:
        with _source(source, cancelled) as (container, kind, candidates):
            container.check()
            return {"source": str(container.source), "kind": kind, "candidates": candidates}
    except AvatarImportError:
        raise
    except (OSError, ValueError, UnicodeError, zipfile.BadZipFile, NotImplementedError, RuntimeError):
        raise AvatarImportError() from None


def _metadata(raw):
    if not 1 <= len(raw) <= MAX_JSON_BYTES:
        raise AvatarImportError("invalid_model")
    try:
        value = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=_json_pairs,
                           parse_constant=_nonfinite)
        if type(value) is not dict:
            raise ValueError()
        return value
    except (ValueError, UnicodeError, RecursionError):
        raise AvatarImportError("invalid_model") from None


def _read_entry(container, entry, limit, cancelled):
    if not 0 <= entry.size <= limit:
        raise AvatarImportError("invalid_model")
    raw = bytearray()
    with container.open(entry) as stream:
        while chunk := stream.read(min(CHUNK_BYTES, limit + 1 - len(raw))):
            _guard(cancelled)
            raw.extend(chunk)
            if len(raw) > limit:
                raise AvatarImportError("invalid_model")
    if len(raw) != entry.size:
        raise AvatarImportError()
    return bytes(raw)


@dataclass
class ImportOwnership:
    """Retain partial imports until only unchanged owned bytes can be removed."""
    root: Path
    directory: Path
    directory_identity: tuple
    files: dict = field(default_factory=dict, repr=False)
    directories: dict = field(default_factory=dict, repr=False)
    published: bool = False
    journal: ImportJournal | None = field(default=None, repr=False)

    def retry_cleanup(self):
        if self.published:
            return True
        if (self.directory.parent != self.root
                or re.fullmatch(r"[0-9a-f]{32}", self.directory.name) is None):
            return False
        try:
            if not self._remove_directory():
                return False
            if self.journal is not None:
                self.journal.remove()
            return True
        except (OSError, ValueError, RuntimeError):
            return False

    def _remove_directory(self):
        try:
            with _pin_cache(self.root), _pin_directory(self.directory):
                info = self.directory.lstat()
                if not _plain_info(info, directory=True) or (info.st_dev, info.st_ino) != self.directory_identity:
                    return False
                for name, record in list(self.files.items()):
                    path = self.directory / name
                    if not path.exists():
                        del self.files[name]
                        continue
                    with _pin_cache(path.parent), _read_pin(path, snapshot_file=True) as stream:
                        before = os.fstat(stream.fileno())
                        if (before.st_dev, before.st_ino) != record["identity"]:
                            return False
                        digest, total = hashlib.sha256(), 0
                        while chunk := stream.read(CHUNK_BYTES):
                            total += len(chunk)
                            if total > record["size"]:
                                return False
                            digest.update(chunk)
                        if (total != record["size"] or digest.hexdigest() != record["sha256"]
                                or _identity(before) != _identity(os.fstat(stream.fileno()))):
                            return False
                    current = path.lstat()
                    if _identity(current) != _identity(before):
                        return False
                    path.unlink()
                    del self.files[name]
                # rmdir removes only empty nodes; unfamiliar files always survive.
                for name, expected in sorted(self.directories.items(),
                                             key=lambda item: item[0].count("/"), reverse=True):
                    path = self.directory / name
                    if not path.exists():
                        continue
                    current = path.lstat()
                    if not _plain_info(current, directory=True) or (current.st_dev, current.st_ino) != expected:
                        return False
                    path.rmdir()
            self.directory.rmdir()
            return True
        except FileNotFoundError:
            try:
                self.directory.lstat()
            except FileNotFoundError:
                return True
            return False

    cleanup = retry_cleanup

    def mkdir(self, relative):
        prefix = ""
        for part in relative.split("/"):
            prefix = part if not prefix else prefix + "/" + part
            if prefix in self.directories:
                continue
            path = self.directory / prefix
            with _pin_cache(path.parent):
                path.mkdir()
                info = path.lstat()
                self.directories[prefix] = (info.st_dev, info.st_ino)
                if self.journal is not None:
                    self.journal.claim_directory(prefix)


def _copy(container, entry, owner, target_name, *, remaining, cancelled, raw=None):
    limit = min(MAX_FILE_BYTES, remaining, MAX_JSON_BYTES if entry.name.endswith(".json") else MAX_FILE_BYTES)
    if not 0 <= entry.size <= limit:
        raise AvatarImportError("invalid_model")
    parent = str(PurePosixPath(target_name).parent)
    if parent != ".":
        owner.mkdir(parent)
    target = owner.directory / target_name
    digest, total, header = hashlib.sha256(), 0, bytearray()
    with ExitStack() as contexts:
        contexts.enter_context(_pin_cache(target.parent))
        stream = io.BytesIO(raw) if raw is not None else contexts.enter_context(container.open(entry))
        output = contexts.enter_context(target.open("xb"))
        info = os.fstat(output.fileno())
        record = {"identity": (info.st_dev, info.st_ino), "size": 0,
                  "sha256": hashlib.sha256().hexdigest()}
        owner.files[target_name] = record
        if owner.journal is not None:
            owner.journal.claim_file(target_name, output)
        while chunk := stream.read(min(CHUNK_BYTES, limit + 1 - total)):
            _guard(cancelled)
            if total + len(chunk) > limit:
                raise AvatarImportError("invalid_model")
            written = output.write(chunk)
            if written != len(chunk):
                raise AvatarImportError("storage")
            total += written
            digest.update(chunk)
            record.update(size=total, sha256=digest.hexdigest())
            if len(header) < MAX_IMAGE_HEADER:
                header.extend(chunk[:MAX_IMAGE_HEADER - len(header)])
        if total != entry.size:
            raise AvatarImportError()
        output.flush()
        os.fsync(output.fileno())
    with _pin_cache(target.parent), _read_pin(target, snapshot_file=True) as verify:
        info = os.fstat(verify.fileno())
        if (info.st_dev, info.st_ino) != record["identity"] or info.st_size != total:
            raise AvatarImportError("storage")
        actual, verified = hashlib.sha256(), 0
        while chunk := verify.read(CHUNK_BYTES):
            _guard(cancelled)
            verified += len(chunk)
            if verified > total:
                raise AvatarImportError("storage")
            actual.update(chunk)
        if (verified != total or actual.hexdigest() != digest.hexdigest()
                or _identity(info) != _identity(os.fstat(verify.fileno()))):
            raise AvatarImportError("storage")
    return {"name": target_name, "size": total, "sha256": digest.hexdigest()}, bytes(header)


def _import(container, candidate, root, cancelled):
    selected = container.entries[candidate]
    original = _read_entry(container, selected, MAX_JSON_BYTES, cancelled)
    metadata = _metadata(original)
    prefix = str(PurePosixPath(candidate).parent)
    prefix = "" if prefix == "." else prefix + "/"
    references, textures = {}, Counter()
    try:
        for container_row, key, texture in _slots(metadata):
            _guard(cancelled)
            name = _relative(container_row[key], reference=True)
            source_name = prefix + name
            if source_name not in container.entries or name == PurePosixPath(candidate).name:
                raise AvatarImportError("invalid_model")
            previous = next((old for old in references if _alias(old) == _alias(name)), None)
            if previous is not None and previous != name:
                raise AvatarImportError("invalid_model")
            references[name] = container.entries[source_name]
            if len(references) > MAX_FILES:
                raise AvatarImportError("invalid_model")
            if texture:
                textures[name] += 1
    except (KeyError, TypeError, ModelValidationError):
        raise AvatarImportError("invalid_model") from None
    if len(references) + 1 > MAX_FILES:
        raise AvatarImportError("invalid_model")
    model_name = "content/" + PurePosixPath(candidate).name
    output_nodes = {}
    _register(output_nodes, _relative(model_name), False)
    for name in references:
        _register(output_nodes, _relative("content/" + name), False)
        if len(output_nodes) > MAX_ENTRIES + 2:
            raise AvatarImportError("invalid_model")
    _guard(cancelled)
    import_id = uuid.uuid4().hex
    directory = root / import_id
    journal = ImportJournal(root, directory, model_name) if os.name == "nt" else None
    try:
        directory.mkdir()
    except OSError:
        if journal is not None:
            journal.remove()
        raise
    info = directory.lstat()
    owner = ImportOwnership(root, directory, (info.st_dev, info.st_ino), journal=journal)
    total, pixels, records = 0, 0, []
    try:
        with _pin_directory(directory):
            if journal is not None:
                journal.claim_directory("")
            entries = [(PurePosixPath(candidate).name, selected, original),
                       *((name, entry, None) for name, entry in references.items())]
            for name, entry, raw in entries:
                _guard(cancelled)
                record, header = _copy(container, entry, owner, "content/" + name,
                                       remaining=MAX_TOTAL_BYTES - total, cancelled=cancelled, raw=raw)
                total += record["size"]
                records.append(record)
                if name in textures:
                    pixels += _check_texture(header) * textures[name]
                    if pixels > MAX_TOTAL_TEXTURE_PIXELS:
                        raise AvatarImportError("invalid_model")
            # The separately retained original is an exact import backup.
            backup = _Entry(BACKUP_NAME, len(original))
            record, _ = _copy(container, backup, owner, BACKUP_NAME,
                              remaining=MAX_TOTAL_BYTES - total, cancelled=cancelled, raw=original)
            records.append(record)
            total += record["size"]
            validate_model(directory / model_name)
            receipt = {"version": 1, "import_id": import_id, "model": model_name,
                       "files": records, "texture_pixels": pixels}
            raw_receipt = json.dumps(receipt, ensure_ascii=False, allow_nan=False,
                                     separators=(",", ":")).encode("utf-8")
            if len(raw_receipt) > MAX_JSON_BYTES:
                raise AvatarImportError("invalid_model")
            container.check()
            _guard(cancelled)
            receipt_entry = _Entry(RECEIPT_NAME, len(raw_receipt))
            record, _ = _copy(container, receipt_entry, owner, RECEIPT_NAME,
                              remaining=MAX_TOTAL_BYTES - total, cancelled=cancelled, raw=raw_receipt)
            total += record["size"]
        # An exclusive directory and its final verified, fsynced receipt form the
        # permanent publication boundary. Windows ancestry pins deny descendant
        # renames; retain those pins rather than relaxing confinement to rename.
        # Interrupted copies have no admitted result and never become a selection.
        owner.published = True
        if journal is not None:
            try:
                journal.commit()
            except (OSError, RuntimeError):
                # A durable receipt remains published if the marker cannot be retired.
                pass
        return {"model_path": str(directory / model_name), "import_id": import_id,
                "file_count": len(records) + 1, "total_bytes": total,
                "receipt_sha256": hashlib.sha256(raw_receipt).hexdigest()}
    except BaseException as error:
        if not owner.retry_cleanup():
            raise AvatarImportError("cleanup", retained_owners=(owner,)) from error
        raise


def import_avatar(root, source, candidate, *, cancelled=None):
    """Copy one explicitly chosen model into immutable app-owned storage."""
    try:
        data_root = _absolute(root)
        chosen = _relative(candidate)
        with _source(source, cancelled) as (container, _kind, candidates):
            if chosen not in candidates:
                raise AvatarImportError("invalid_model")
            store = data_root / "avatar-imports"
            with _pin_cache(store, create=True):
                return _import(container, chosen, store, cancelled)
    except AvatarImportError:
        raise
    except RecoveryError:
        raise AvatarImportError("storage") from None
    except (ModelValidationError, ValueError, UnicodeError, RecursionError):
        raise AvatarImportError("invalid_model") from None
    except (zipfile.BadZipFile, NotImplementedError, RuntimeError):
        raise AvatarImportError() from None
    except OSError:
        raise AvatarImportError("storage") from None


def _managed_path(root, model_path):
    """Classify lexical ownership before reading either selected path."""
    try:
        root_text = os.fspath(root)
        if not isinstance(root_text, str):
            raise ValueError()
        data_root = Path(root_text)
        if not data_root.is_absolute() or ".." in data_root.parts:
            raise ValueError()
        if model_path == "":
            return None
        selected_text = os.fspath(model_path)
        if not isinstance(selected_text, str):
            raise ValueError()
        selected = Path(selected_text)
        store = data_root / "avatar-imports"
        if not selected.is_relative_to(store):
            return None
        relative = selected.relative_to(store)
        if (".." in selected.parts or len(relative.parts) != 3
                or re.fullmatch(r"[0-9a-f]{32}", relative.parts[0]) is None
                or relative.parts[1] != "content"
                or not relative.parts[2].endswith(".model3.json")):
            raise ValueError()
        _relative(relative.as_posix())
        return data_root, selected, store / relative.parts[0], relative.parts[0]
    except (ValueError, TypeError, UnicodeError):
        raise AvatarImportError("invalid_model") from None


def _receipt_records(receipt, import_id, model_name, receipt_size):
    if (set(receipt) != {"version", "import_id", "model", "files", "texture_pixels"}
            or type(receipt["version"]) is not int or receipt["version"] != 1
            or receipt["import_id"] != import_id or receipt["model"] != model_name
            or type(receipt["files"]) is not list
            or not 4 <= len(receipt["files"]) <= MAX_FILES + 1
            or type(receipt["texture_pixels"]) is not int
            or not 1 <= receipt["texture_pixels"] <= MAX_TOTAL_TEXTURE_PIXELS):
        raise AvatarImportError("invalid_model")
    records, nodes, total = {}, {}, receipt_size
    for row in receipt["files"]:
        if type(row) is not dict or set(row) != {"name", "size", "sha256"}:
            raise AvatarImportError("invalid_model")
        name = _relative(row["name"])
        if (name != BACKUP_NAME and not name.startswith("content/")
                or type(row["size"]) is not int or not 0 <= row["size"] <= MAX_FILE_BYTES
                or name.endswith(".json") and row["size"] > MAX_JSON_BYTES
                or type(row["sha256"]) is not str
                or re.fullmatch(r"[0-9a-f]{64}", row["sha256"]) is None):
            raise AvatarImportError("invalid_model")
        _register(nodes, name, False)
        records[name] = row
        total += row["size"]
        if total > MAX_TOTAL_BYTES:
            raise AvatarImportError("invalid_model")
    if (BACKUP_NAME not in records or model_name not in records
            or records[BACKUP_NAME]["size"] != records[model_name]["size"]
            or records[BACKUP_NAME]["sha256"] != records[model_name]["sha256"]
            or not 1 <= records[model_name]["size"] <= MAX_JSON_BYTES):
        raise AvatarImportError("invalid_model")
    return records, total


def _receipt_tree(directory, names, pins):
    """Inspect only the chosen import; unknown nodes are preserved and rejected."""
    expected_files = {*names, RECEIPT_NAME}
    expected_directories = set()
    for name in expected_files:
        parent = PurePosixPath(name).parent
        while str(parent) != ".":
            expected_directories.add(parent.as_posix())
            parent = parent.parent
    pending, actual_files, actual_directories, count = [directory], set(), set(), 0
    while pending:
        parent = pending.pop()
        with os.scandir(parent) as children:
            for child in children:
                count += 1
                if count > MAX_ENTRIES + 4:
                    raise AvatarImportError("invalid_model")
                path = Path(child.path)
                name = path.relative_to(directory).as_posix()
                info = path.lstat()
                is_directory = stat.S_ISDIR(info.st_mode)
                if not _plain_info(info, directory=is_directory):
                    raise AvatarImportError("invalid_model")
                if is_directory:
                    if name not in expected_directories:
                        raise AvatarImportError("invalid_model")
                    if pins is not None:
                        pins.enter_context(_pin_directory(path))
                    actual_directories.add(name)
                    pending.append(path)
                else:
                    if name not in expected_files:
                        raise AvatarImportError("invalid_model")
                    actual_files.add(name)
    if actual_files != expected_files or actual_directories != expected_directories:
        raise AvatarImportError("invalid_model")


def _verify_record(path, record, pins):
    stream = pins.enter_context(_read_pin(path, snapshot_file=True))
    before = os.fstat(stream.fileno())
    if (not _plain_info(before) or before.st_size != record["size"]
            or _identity(path.lstat()) != _identity(before)):
        raise AvatarImportError("invalid_model")
    digest, total = hashlib.sha256(), 0
    while chunk := stream.read(CHUNK_BYTES):
        total += len(chunk)
        if total > record["size"]:
            raise AvatarImportError("invalid_model")
        digest.update(chunk)
    if (total != record["size"] or digest.hexdigest() != record["sha256"]
            or _identity(before) != _identity(os.fstat(stream.fileno()))):
        raise AvatarImportError("invalid_model")
    stream.seek(0)
    return stream, _identity(before)


def admit_imported_avatar(root, model_path):
    """Require a complete immutable receipt before using a managed avatar path.

    Paths outside the selected root's import store (including an empty saved
    choice) return None without filesystem work. Managed paths verify one fixed
    receipt, exact original backup, all declared bytes and every current node.
    This worker operation never adopts, repairs or deletes existing files.
    """
    located = _managed_path(root, model_path)
    if located is None:
        return None
    data_root, selected, directory, import_id = located
    try:
        _absolute(data_root)
        _absolute(selected)
        model_name = selected.relative_to(directory).as_posix()
        with _pin_cache(directory), ExitStack() as pins:
            receipt_path = directory / RECEIPT_NAME
            receipt_stream = pins.enter_context(_read_pin(receipt_path, snapshot_file=True))
            receipt_before = os.fstat(receipt_stream.fileno())
            if not _plain_info(receipt_before) or not 1 <= receipt_before.st_size <= MAX_JSON_BYTES:
                raise AvatarImportError("invalid_model")
            receipt_raw = receipt_stream.read(MAX_JSON_BYTES + 1)
            if (len(receipt_raw) != receipt_before.st_size
                    or _identity(receipt_before) != _identity(os.fstat(receipt_stream.fileno()))):
                raise AvatarImportError("invalid_model")
            receipt = _metadata(receipt_raw)
            records, total = _receipt_records(receipt, import_id, model_name, len(receipt_raw))
            _receipt_tree(directory, records, pins)
            streams, identities = {}, {}
            for name, record in records.items():
                streams[name], identities[name] = _verify_record(directory / name, record, pins)
            model_raw = streams[model_name].read(MAX_JSON_BYTES + 1)
            if model_raw != streams[BACKUP_NAME].read(MAX_JSON_BYTES + 1):
                raise AvatarImportError("invalid_model")
            metadata = _metadata(model_raw)
            references, textures = set(), Counter()
            for container, key, texture in _slots(metadata):
                name = "content/" + _relative(container[key], reference=True)
                references.add(name)
                if len(references) + 1 > MAX_FILES or name == model_name:
                    raise AvatarImportError("invalid_model")
                if texture:
                    textures[name] += 1
            if set(records) != {model_name, BACKUP_NAME, *references}:
                raise AvatarImportError("invalid_model")
            pixels = 0
            for name, multiplicity in textures.items():
                streams[name].seek(0)
                pixels += _check_texture(streams[name].read(MAX_IMAGE_HEADER)) * multiplicity
                if pixels > MAX_TOTAL_TEXTURE_PIXELS:
                    raise AvatarImportError("invalid_model")
            if pixels != receipt["texture_pixels"]:
                raise AvatarImportError("invalid_model")
            descriptor = validate_model(selected)
            if descriptor.path != selected:
                raise AvatarImportError("invalid_model")
            _receipt_tree(directory, records, None)
            # Hold every file and directory pin through this final proof; a
            # replacement cannot become admitted after its own hash was checked.
            for name, identity in identities.items():
                if (_identity(os.fstat(streams[name].fileno())) != identity
                        or _identity((directory / name).lstat()) != identity):
                    raise AvatarImportError("invalid_model")
            if (_identity(os.fstat(receipt_stream.fileno())) != _identity(receipt_before)
                    or _identity(receipt_path.lstat()) != _identity(receipt_before)):
                raise AvatarImportError("invalid_model")
            return {"model_path": str(selected), "import_id": import_id,
                    "file_count": len(records) + 1, "total_bytes": total,
                    "receipt_sha256": hashlib.sha256(receipt_raw).hexdigest()}
    except (AvatarImportError, ModelValidationError, OSError, ValueError, TypeError,
            UnicodeError, RecursionError, RuntimeError):
        raise AvatarImportError("invalid_model") from None
