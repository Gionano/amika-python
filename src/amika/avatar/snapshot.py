"""Private, bounded avatar copies pinned throughout a renderer child's lifetime.

Source assets are copied during this stage, not frozen at the earlier validation
instant. A ready lease contains only flat private references and a trusted hash
manifest; native parsing/rendering still belongs to isolated children.
"""

from contextlib import ExitStack, contextmanager
import ctypes
from dataclasses import dataclass, field, replace
import hashlib
import json
import math
import os
from pathlib import Path, PureWindowsPath
import posixpath
import re
import stat
import struct
import time

from .model import ModelDescriptor, ModelValidationError
from .physics import PreparedModel, _DirectoryInformation, _pin_cache, _pin_directory
from .physics import prepare_body_physics


MAX_FILES = 4096
MAX_FILE_BYTES = 128 * 1024 * 1024
MAX_TOTAL_BYTES = 512 * 1024 * 1024
MAX_JSON_BYTES = 8 * 1024 * 1024
MAX_IMAGE_DIMENSION = 8192
MAX_IMAGE_PIXELS = 64 * 1024 * 1024
MAX_TOTAL_TEXTURE_PIXELS = 128 * 1024 * 1024
MAX_IMAGE_HEADER = 256 * 1024
CHUNK_BYTES = 1024 * 1024
MODEL_NAME = "snapshot.model3.json"
MANIFEST_NAME = "manifest.json"
SOURCE_BACKUP_NAME = "original-model3.json"
_ASSET_NAME = re.compile(r"asset-[0-9]{4}\.[a-z0-9]{1,16}")
_SHA256 = re.compile(r"[0-9a-f]{64}")


def _json_pairs(items):
    result = {}
    for key, value in items:
        if key in result:
            raise ModelValidationError("Duplicate snapshot metadata fields.")
        result[key] = value
    return result


def _nonfinite(value):
    raise ModelValidationError("Invalid snapshot numeric values.")


def _read_json(value):
    if (not isinstance(value, str) or not value
            or len(value.encode("utf-8")) > MAX_JSON_BYTES):
        raise ModelValidationError("Invalid snapshot metadata size.")
    try:
        data = json.loads(value, object_pairs_hook=_json_pairs, parse_constant=_nonfinite)
    except (ValueError, RecursionError) as error:
        raise ModelValidationError("Invalid snapshot metadata.") from error
    if type(data) is not dict:
        raise ModelValidationError("Invalid snapshot metadata object.")
    return data


def _json_text(value, *, sort_keys=False):
    # The audited native binding can crash after loading reordered model keys.
    # Preserve vendor-consumed model/physics field order from validated inputs.
    result = json.dumps(value, ensure_ascii=False, allow_nan=False,
                        separators=(",", ":"), sort_keys=sort_keys)
    if len(result.encode("utf-8")) > MAX_JSON_BYTES:
        raise ModelValidationError("Snapshot metadata exceeds its limit.")
    return result


def _owns(directory, root):
    return (isinstance(directory, Path) and isinstance(root, Path)
            and directory.is_absolute() and root.is_absolute()
            and ".." not in directory.parts and ".." not in root.parts
            and directory.parent == root
            and re.fullmatch(r"amika-avatar-[0-9a-f]{32}", directory.name) is not None)


def _known_files(references, *, source_backup=False):
    if (type(references) is not tuple or not 1 <= len(references) <= MAX_FILES
            or len(set(references)) != len(references)
            or any(not isinstance(path, Path) or not path.is_absolute() for path in references)):
        raise ModelValidationError("Invalid snapshot reference catalogue.")
    names = []
    for index, path in enumerate(references):
        suffix = path.suffix.lower()
        if re.fullmatch(r"\.[a-z0-9]{1,16}", suffix) is None:
            suffix = ".bin"
        names.append(f"asset-{index:04d}{suffix}")
    return (*names, *((SOURCE_BACKUP_NAME,) if source_backup else ()), MODEL_NAME, MANIFEST_NAME)


def _asset_names(names):
    return names[:-3] if names[-3:-2] == (SOURCE_BACKUP_NAME,) else names[:-2]


def _admit_lease(lease):
    if (not isinstance(lease, SnapshotLease) or not _owns(lease._directory, lease._cache_root)
            or type(lease.known_files) is not tuple or not 3 <= len(lease.known_files) <= MAX_FILES + 3
            or type(lease.journal_required) is not bool
            or lease.known_files[-2:] != (MODEL_NAME, MANIFEST_NAME)
            or len(set(lease.known_files)) != len(lease.known_files)
            or any(not isinstance(name, str) or _ASSET_NAME.fullmatch(name) is None
                   for name in _asset_names(lease.known_files))
            or not 1 <= len(_asset_names(lease.known_files)) <= MAX_FILES):
        raise ModelValidationError("Invalid snapshot cleanup ownership.")
    if any(int(name[6:10]) != index for index, name in enumerate(_asset_names(lease.known_files))):
        raise ModelValidationError("Invalid snapshot file order.")


def asset_names(lease):
    """Admitted native asset catalogue, excluding authenticated metadata backup."""
    _admit_lease(lease)
    return _asset_names(lease.known_files)


@dataclass
class SnapshotLease(PreparedModel):
    known_files: tuple[str, ...] = field(default=(), repr=False)
    manifest_json: str = field(default="", repr=False)
    journal_required: bool = field(default=False, repr=False)

    def close(self, timeout=3.0):
        """Only controller work here; known-file filesystem cleanup stays in a child."""
        if type(timeout) not in (int, float) or not math.isfinite(timeout) or timeout < 0:
            return False
        deadline = time.monotonic() + timeout
        if not self._cleanup_lock.acquire(timeout=max(0, deadline - time.monotonic())):
            return False
        try:
            if self._directory is None:
                return True
            try:
                _admit_lease(self)
            except ModelValidationError:
                return False
            task = self._cleanup_task
            if task is None:
                remaining = max(0, deadline - time.monotonic())
                if remaining == 0:
                    return False
                try:
                    from .file_worker import AvatarFileTask
                    task = AvatarFileTask("cleanup_snapshot", (self,),
                                          timeout=min(120, max(0.1, remaining)))
                except Exception:
                    return False
                self._cleanup_task = task
            try:
                task.wait(max(0, deadline - time.monotonic()))
                closed = task.close(timeout=max(0, deadline - time.monotonic()))
                result = task.result
            except Exception:
                return False
            if closed and task.stopped:
                self._cleanup_task = None
                if result is not None and result.valid and result.value is True:
                    self._directory = None
                    return True
            return False
        finally:
            self._cleanup_lock.release()

    def _close_local(self):
        """Delete only predetermined flat names; keep unknown files and directories."""
        if self._directory is None:
            return True
        if self.journal_required:
            # Production cleanup must retain authenticated file identities.
            return False
        try:
            _admit_lease(self)
            directory = self._directory
            with _pin_cache(self._cache_root):
                with _pin_directory(directory):
                    for name in self.known_files:
                        (directory / name).unlink(missing_ok=True)
                directory.rmdir()
        except FileNotFoundError:
            pass
        except (OSError, ValueError, RuntimeError):
            return False
        self._directory = None
        return True


def snapshot_placeholder(descriptor, cache_root, owned_directory, *, bank_selection=None,
                         source_backup=False):
    """Compute cleanup ownership without any filesystem reads or creation."""
    if not isinstance(descriptor, ModelDescriptor) or not _owns(Path(owned_directory), Path(cache_root)):
        raise ModelValidationError("Invalid owned snapshot directory.")
    directory, root = Path(owned_directory), Path(cache_root)
    if type(source_backup) is not bool:
        raise ModelValidationError("Invalid snapshot backup selection.")
    names = _known_files(descriptor.references,
                         source_backup=source_backup or bank_selection is not None)
    metadata, _ = _rewritten_metadata(descriptor, names, bank_selection=bank_selection)
    targets = tuple(directory / name for name in _asset_names(names))
    physics = None
    if descriptor.physics_path is not None:
        try:
            physics = targets[descriptor.references.index(descriptor.physics_path)]
        except ValueError as error:
            raise ModelValidationError("Invalid physics snapshot reference.") from error
    candidate = replace(descriptor, path=directory / MODEL_NAME, references=targets,
                        physics_path=physics, model_json=_json_text(metadata))
    return SnapshotLease(candidate, (), directory, root, names)


def _file_api():
    api = ctypes.WinDLL("kernel32", use_last_error=True)
    from ctypes import wintypes
    api.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
        wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    api.CreateFileW.restype = wintypes.HANDLE
    api.GetFileInformationByHandle.argtypes = [wintypes.HANDLE,
        ctypes.POINTER(_DirectoryInformation)]
    api.GetFileInformationByHandle.restype = wintypes.BOOL
    api.CloseHandle.argtypes = [wintypes.HANDLE]
    api.CloseHandle.restype = wintypes.BOOL
    return api


@contextmanager
def _read_pin(path, *, snapshot_file=False):
    """Windows read handle denies writes/deletion, including other path aliases."""
    if os.name != "nt":
        if path.resolve(strict=True) != path or path.is_symlink():
            raise ModelValidationError("Snapshot files must not use symbolic links.")
        with path.open("rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or (snapshot_file and info.st_nlink != 1):
                raise ModelValidationError("Invalid snapshot file node.")
            yield stream
        return
    import msvcrt
    api = _file_api()
    handle = api.CreateFileW(str(path), 0x80000000, 0x1, None, 3, 0x00200000, None)
    if handle is None or handle == ctypes.c_void_p(-1).value:
        raise OSError(ctypes.get_last_error(), "The snapshot file could not be pinned.")
    owned = True
    try:
        info = _DirectoryInformation()
        if (not api.GetFileInformationByHandle(handle, ctypes.byref(info))
                or info.attributes & (0x10 | 0x400) or (snapshot_file and info.links != 1)):
            raise ModelValidationError("Invalid snapshot file node.")
        fd = msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY)
        owned = False
        with os.fdopen(fd, "rb") as stream:
            yield stream
    finally:
        if owned and not api.CloseHandle(handle):
            raise OSError(ctypes.get_last_error(), "The snapshot file handle did not close.")


def _identity(info):
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _hash_stream(stream, *, limit=MAX_FILE_BYTES):
    before = os.fstat(stream.fileno())
    if not stat.S_ISREG(before.st_mode) or not 0 <= before.st_size <= limit:
        raise ModelValidationError("Snapshot asset exceeds its byte limit.")
    digest, total = hashlib.sha256(), 0
    stream.seek(0)
    while chunk := stream.read(CHUNK_BYTES):
        total += len(chunk)
        if total > limit:
            raise ModelValidationError("Snapshot asset exceeds its byte limit.")
        digest.update(chunk)
    if total != before.st_size or _identity(before) != _identity(os.fstat(stream.fileno())):
        raise ModelValidationError("An asset changed while it was read.")
    stream.seek(0)
    return total, digest.hexdigest()


def _image_dimensions(header):
    if (len(header) >= 24 and header[:8] == b"\x89PNG\r\n\x1a\n"
            and header[8:12] == struct.pack("!I", 13) and header[12:16] == b"IHDR"):
        return struct.unpack("!II", header[16:24])
    if header[:2] == b"\xff\xd8":
        offset = 2
        while offset < len(header):
            if header[offset] != 0xFF:
                break
            while offset < len(header) and header[offset] == 0xFF:
                offset += 1
            if offset >= len(header):
                break
            marker = header[offset]
            offset += 1
            if marker in (0xD8, 0x01, *range(0xD0, 0xD8)):
                continue
            if offset + 2 > len(header):
                break
            size = struct.unpack("!H", header[offset:offset + 2])[0]
            if size < 2 or offset + size > len(header):
                break
            if marker in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7,
                          0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF) and size >= 7:
                height, width = struct.unpack("!HH", header[offset + 3:offset + 7])
                return width, height
            offset += size
    raise ModelValidationError("Textures require bounded PNG or JPEG image headers.")


def _check_texture(header):
    width, height = _image_dimensions(header)
    if (not 1 <= width <= MAX_IMAGE_DIMENSION or not 1 <= height <= MAX_IMAGE_DIMENSION
            or width * height > MAX_IMAGE_PIXELS):
        raise ModelValidationError("Texture dimensions exceed the snapshot limit.")
    return width * height


def _copy_asset(source, target, *, texture=False, remaining=MAX_TOTAL_BYTES, claim=None):
    """Copy once, fence source changes, and rehash the target before admission."""
    with _pin_cache(source.parent):
        with _read_pin(source) as stream:
            before = os.fstat(stream.fileno())
            limit = min(MAX_FILE_BYTES, remaining)
            if not stat.S_ISREG(before.st_mode) or not 0 <= before.st_size <= limit:
                raise ModelValidationError("Snapshot assets exceed their byte limit.")
            digest, total, header = hashlib.sha256(), 0, bytearray()
            with target.open("xb") as output:
                if claim is not None:
                    claim(output)
                while chunk := stream.read(CHUNK_BYTES):
                    total += len(chunk)
                    if total > limit:
                        raise ModelValidationError("Snapshot assets exceed their byte limit.")
                    digest.update(chunk)
                    if len(header) < MAX_IMAGE_HEADER:
                        header.extend(chunk[:MAX_IMAGE_HEADER - len(header)])
                    output.write(chunk)
            if total != before.st_size or _identity(before) != _identity(os.fstat(stream.fileno())):
                raise ModelValidationError("An asset changed while it was copied.")
    pixels = _check_texture(bytes(header)) if texture else 0
    with _read_pin(target, snapshot_file=True) as verify:
        actual_size, actual_hash = _hash_stream(verify, limit=limit)
    if actual_size != total or actual_hash != digest.hexdigest():
        raise ModelValidationError("Snapshot copy verification failed.")
    return {"name": target.name, "size": total, "sha256": actual_hash}, pixels


def _write_asset(target, data, remaining, *, claim=None):
    if len(data) > min(MAX_FILE_BYTES, remaining):
        raise ModelValidationError("Snapshot assets exceed their byte limit.")
    with target.open("xb") as stream:
        if claim is not None:
            claim(stream)
        stream.write(data)
    with _read_pin(target, snapshot_file=True) as verify:
        size, digest = _hash_stream(verify, limit=min(MAX_FILE_BYTES, remaining))
    if size != len(data) or digest != hashlib.sha256(data).hexdigest():
        raise ModelValidationError("Snapshot metadata verification failed.")
    return {"name": target.name, "size": size, "sha256": digest}


def _slots(metadata):
    refs = metadata.get("FileReferences")
    if metadata.get("Version") != 3 or type(refs) is not dict or "model" in metadata:
        raise ModelValidationError("Invalid validated snapshot model.")
    yield refs, "Moc", False
    textures = refs.get("Textures")
    if type(textures) is not list or not textures:
        raise ModelValidationError("Invalid snapshot textures.")
    for index in range(len(textures)):
        yield textures, index, True
    for key in ("Physics", "Pose", "DisplayInfo", "UserData"):
        if refs.get(key):
            yield refs, key, False
    expressions, motions = refs.get("Expressions", []), refs.get("Motions", {})
    if type(expressions) is not list or type(motions) is not dict:
        raise ModelValidationError("Invalid snapshot animation catalogue.")
    for item in expressions:
        if type(item) is not dict:
            raise ModelValidationError("Invalid snapshot expression.")
        yield item, "File", False
    for items in motions.values():
        if type(items) is not list:
            raise ModelValidationError("Invalid snapshot motion group.")
        for item in items:
            if type(item) is not dict:
                raise ModelValidationError("Invalid snapshot motion.")
            yield item, "File", False
            if item.get("Sound"):
                yield item, "Sound", False


def _rewritten_metadata(descriptor, names, *, bank_selection=None):
    """Pure mapping; internal symlink aliases require a richer validated descriptor."""
    metadata = _read_json(descriptor.model_json)
    paths = {path: index for index, path in enumerate(descriptor.references)}
    external, expression_rows = {}, ()
    if bank_selection is not None:
        from .bank_import import expression_sources
        external = expression_sources(descriptor, bank_selection)
        expression_rows = metadata["FileReferences"].get("Expressions", [])
    textures, used = {}, set()
    for container, key, texture in _slots(metadata):
        name = container.get(key) if isinstance(container, dict) else container[key]
        if (not isinstance(name, str) or not name or "\0" in name or ":" in name
                or PureWindowsPath(name).drive or PureWindowsPath(name).is_absolute()):
            raise ModelValidationError("Invalid snapshot asset reference.")
        relative = posixpath.normpath(name.replace("\\", "/"))
        source = descriptor.path.parent / relative
        if relative == ".." or relative.startswith("../") or relative.startswith("/"):
            source = Path(os.path.normpath(str(source)))
            if (source not in external or key != "File"
                    or not any(container is row for row in expression_rows)):
                raise ModelValidationError("Snapshot references must stay inside the selected root.")
        if source not in paths:
            raise ModelValidationError("Snapshots require validated plain asset references.")
        index = paths[source]
        used.add(source)
        if texture:
            textures[source] = textures.get(source, 0) + 1
        container[key] = names[index]
    if used != set(descriptor.references):
        raise ModelValidationError("Snapshot reference catalogue does not match metadata.")
    return metadata, textures


def snapshot(descriptor, parameter_ids, cache_root, owned_directory, *, owner=None,
             bank_selection=None):
    """Filesystem child operation; make one independently validated private copy."""
    if bank_selection is not None:
        if type(parameter_ids) is not tuple or parameter_ids:
            raise ModelValidationError("Expression staging requires an untransformed catalogue.")
        from .bank_import import expression_sources, pin_expression_model
        expected = expression_sources(descriptor, bank_selection)
        with pin_expression_model(descriptor, bank_selection) as original:
            return _snapshot(descriptor, parameter_ids, cache_root, owned_directory, owner=owner,
                             bank_selection=bank_selection, backup_bytes=original,
                             expected_expressions=expected)
    return _snapshot(descriptor, parameter_ids, cache_root, owned_directory, owner=owner)


def snapshot_imported(source, parameter_ids, cache_root, owned_directory, *, owner=None):
    """Derive physics once from a pinned raw stage, preserving its exact backup."""
    if (not isinstance(source, SnapshotLease) or SOURCE_BACKUP_NAME not in source.known_files
            or source.body_parameters):
        raise ModelValidationError("An imported source snapshot is required.")
    with pin_snapshot(source):
        backup = source._directory / SOURCE_BACKUP_NAME
        with _read_pin(backup, snapshot_file=True) as stream:
            original = stream.read(MAX_JSON_BYTES + 1)
        if not 1 <= len(original) <= MAX_JSON_BYTES:
            raise ModelValidationError("Invalid imported source metadata size.")
        return _snapshot(source.descriptor, parameter_ids, cache_root, owned_directory,
                         owner=owner, backup_bytes=original)


def _snapshot(descriptor, parameter_ids, cache_root, owned_directory, *, owner=None,
              bank_selection=None, backup_bytes=None, expected_expressions=None):
    lease = snapshot_placeholder(descriptor, cache_root, owned_directory,
                                 bank_selection=bank_selection,
                                 source_backup=backup_bytes is not None)
    lease.journal_required = owner is not None
    metadata, textures = _rewritten_metadata(descriptor, lease.known_files,
                                             bank_selection=bank_selection)
    physics_json, body = None, ()
    if descriptor.physics_json is not None:
        physics, body = prepare_body_physics(_read_json(descriptor.physics_json), parameter_ids)
        physics_json = _json_text(physics)
    model_json = _json_text(metadata)
    lease.descriptor = replace(lease.descriptor, model_json=model_json, physics_json=physics_json)
    lease.body_parameters = body
    entries, total, texture_pixels = [], 0, 0
    with _pin_cache(lease._cache_root, create=True):
        if owner is not None:
            from .recovery import (RecoveryError, claim_snapshot_directory,
                                   claim_snapshot_file, register_snapshot_owner)
            register_snapshot_owner(lease, owner)
        lease._directory.mkdir(exist_ok=False)
        if owner is not None and not claim_snapshot_directory(lease, owner):
            raise RecoveryError("unsafe_snapshot")

        def claim_for(target):
            if owner is None:
                return None
            return lambda output: claim_snapshot_file(lease, target.name, output, owner)

        with _pin_directory(lease._directory):
            for source, target in zip(descriptor.references, lease.descriptor.references, strict=True):
                if source == descriptor.physics_path:
                    if physics_json is None:
                        raise ModelValidationError("Missing validated physics snapshot.")
                    entry = _write_asset(target, physics_json.encode("utf-8"), MAX_TOTAL_BYTES - total,
                                         claim=claim_for(target))
                else:
                    entry, pixels = _copy_asset(source, target, texture=source in textures,
                                                remaining=MAX_TOTAL_BYTES - total, claim=claim_for(target))
                    texture_pixels += pixels * textures.get(source, 0)
                    if texture_pixels > MAX_TOTAL_TEXTURE_PIXELS:
                        raise ModelValidationError("Textures exceed the aggregate pixel limit.")
                    expected = (expected_expressions or {}).get(source)
                    if expected is not None and (entry["size"] != expected.size
                                                 or entry["sha256"] != expected.sha256):
                        raise ModelValidationError("Selected bank expression changed.")
                entries.append(entry)
                total += entry["size"]
            if backup_bytes is not None:
                backup = lease._directory / SOURCE_BACKUP_NAME
                entry = _write_asset(backup, backup_bytes, MAX_TOTAL_BYTES - total,
                                     claim=claim_for(backup))
                entries.append(entry)
                total += entry["size"]
            entry = _write_asset(lease.descriptor.path, model_json.encode("utf-8"), MAX_TOTAL_BYTES - total,
                                 claim=claim_for(lease.descriptor.path))
            entries.append(entry)
            total += entry["size"]
            lease.manifest_json = _json_text({"version": 1, "model": MODEL_NAME, "files": entries},
                                             sort_keys=True)
            _write_asset(lease._directory / MANIFEST_NAME, lease.manifest_json.encode("utf-8"),
                         MAX_TOTAL_BYTES - total, claim=claim_for(lease._directory / MANIFEST_NAME))
    return lease


def _manifest(lease):
    data = _read_json(lease.manifest_json)
    if (set(data) != {"version", "model", "files"} or type(data["version"]) is not int
            or data["version"] != 1 or data["model"] != MODEL_NAME or type(data["files"]) is not list
            or len(data["files"]) != len(lease.known_files) - 1):
        raise ModelValidationError("Invalid trusted snapshot manifest.")
    total = len(lease.manifest_json.encode("utf-8"))
    for entry, name in zip(data["files"], lease.known_files[:-1], strict=True):
        if (type(entry) is not dict or set(entry) != {"name", "size", "sha256"}
                or entry["name"] != name or type(entry["size"]) is not int
                or not 0 <= entry["size"] <= MAX_FILE_BYTES
                or not isinstance(entry["sha256"], str) or _SHA256.fullmatch(entry["sha256"]) is None):
            raise ModelValidationError("Invalid trusted snapshot hash catalogue.")
        if name == SOURCE_BACKUP_NAME and not 1 <= entry["size"] <= MAX_JSON_BYTES:
            raise ModelValidationError("Invalid original model metadata size.")
        total += entry["size"]
    if total > MAX_TOTAL_BYTES:
        raise ModelValidationError("Snapshot manifest exceeds the total byte limit.")
    return data["files"]


@contextmanager
def pin_snapshot(lease, *, writable_ancestors=False):
    """Renderer-child admission; keep Windows read/ancestry pins through SDK disposal."""
    _admit_lease(lease)
    entries = _manifest(lease)
    directory = lease._directory
    native_names = asset_names(lease)
    if (lease.descriptor.path != directory / MODEL_NAME
            or lease.descriptor.references != tuple(directory / name for name in native_names)):
        raise ModelValidationError("Invalid private snapshot descriptor.")
    metadata = _read_json(lease.descriptor.model_json)
    referenced = set()
    textures = {}
    for container, key, texture in _slots(metadata):
        name = container.get(key) if isinstance(container, dict) else container[key]
        if not isinstance(name, str) or name not in native_names:
            raise ModelValidationError("The renderer descriptor has external asset references.")
        referenced.add(directory / name)
        if texture:
            textures[name] = textures.get(name, 0) + 1
    if referenced != set(lease.descriptor.references):
        raise ModelValidationError("The renderer reference catalogue does not match its snapshot.")
    physics_name = metadata["FileReferences"].get("Physics")
    if (bool(physics_name) != (lease.descriptor.physics_path is not None)
            or (lease.descriptor.physics_json is None) != (lease.descriptor.physics_path is None)
            or (lease.descriptor.physics_path is not None
                and (not isinstance(physics_name, str)
                     or lease.descriptor.physics_path != directory / physics_name))):
        raise ModelValidationError("Invalid private physics descriptor.")
    with ExitStack() as pins:
        # The app data directory can be an ancestor. Keep its identity pinned
        # while permitting atomic writes to sibling settings and progress files.
        pins.enter_context(_pin_cache(lease._cache_root, writable_ancestors=writable_ancestors))
        pins.enter_context(_pin_directory(directory))
        manifest = pins.enter_context(_read_pin(directory / MANIFEST_NAME, snapshot_file=True))
        size, digest = _hash_stream(manifest, limit=MAX_JSON_BYTES)
        expected_manifest = lease.manifest_json.encode("utf-8")
        if size != len(expected_manifest) or digest != hashlib.sha256(expected_manifest).hexdigest():
            raise ModelValidationError("The snapshot manifest changed.")
        texture_pixels = 0
        for entry in entries:
            name = entry["name"]
            stream = pins.enter_context(_read_pin(directory / name, snapshot_file=True))
            size, digest = _hash_stream(stream)
            if size != entry["size"] or digest != entry["sha256"]:
                raise ModelValidationError("A private snapshot asset changed.")
            if name == MODEL_NAME:
                expected = lease.descriptor.model_json.encode("utf-8")
                if size != len(expected) or digest != hashlib.sha256(expected).hexdigest():
                    raise ModelValidationError("The snapshot model metadata changed.")
            if lease.descriptor.physics_path == directory / name:
                expected = lease.descriptor.physics_json.encode("utf-8")
                if size != len(expected) or digest != hashlib.sha256(expected).hexdigest():
                    raise ModelValidationError("The snapshot physics metadata changed.")
            if name in textures:
                texture_pixels += _check_texture(stream.read(MAX_IMAGE_HEADER)) * textures[name]
                if texture_pixels > MAX_TOTAL_TEXTURE_PIXELS:
                    raise ModelValidationError("Textures exceed the aggregate pixel limit.")
        yield lease
