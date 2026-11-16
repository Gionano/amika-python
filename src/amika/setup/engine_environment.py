"""Offline embedded environment derivation, exact copies and retained read pins.

No interpreter, pip, venv, wheel, entry point or service is run here. Copy receipts
do not establish interpreter verification and never update an engine selection.
Only a live stage owner can delete its original files; receipt replay cannot.
"""

from __future__ import annotations

import base64
import csv
import ctypes
from ctypes import wintypes
from dataclasses import dataclass, field
import hashlib
import io
import json
import os
from pathlib import Path, PurePosixPath
import shutil
import threading
import time
from urllib.parse import urlsplit
import zipfile

from .engine_contract import EngineBootstrapContract, contract_digest, validate_contract, wheel_terms_member
from .engine_manifest import EngineComponent, canonical_digest
from .engine_store import RecoveryHandle, _recovery_pins
from .engine_wheels import (CHUNK_BYTES, WheelFile, WheelReadOwner, WheelSpec, WheelTarget,
    WheelValidationError, _central_directory, _members, _native_identity, _open_wheel,
    _path, _alias, _wheel_api, admit_wheel, admit_wheel_terms, validate_descriptor_closure)
from amika.avatar.physics import _DirectoryInformation

MAX_ENVIRONMENT_BYTES = 64 * 1024**3
MAX_ENVIRONMENT_FILES = 100_000
MAX_RECIPE_BYTES = 32 * 1024**2
MAX_GENERATED_BYTES = 64 * 1024**2
MAX_STDLIB_ZIP_BYTES = 128 * 1024**2
MAX_STDLIB_INFLATED_BYTES = 512 * 1024**2
DISK_RESERVE_BYTES = 128 * 1024**2
DIRECTORY_DELETE_RETRY_SECONDS = .25
PATH_CONFIG = b"python311.zip\n.\n../site\n"
_owners = {}
_owners_lock = threading.Lock()


class EnvironmentError(RuntimeError):
    def __init__(self, code, *, retained_owners=()):
        self.code = code
        self.retained_owners = tuple(retained_owners)
        super().__init__(code)


def _fail(code):
    raise EnvironmentError(code)


def _guard(cancel):
    if cancel is not None and (cancel() if callable(cancel) else cancel.is_set()):
        _fail("ENVIRONMENT_CANCELLED")


def _absolute(path):
    try:
        path = Path(path)
        if (not path.is_absolute() or path == Path(path.anchor) or ".." in path.parts
                or path.resolve() != path):
            raise ValueError()
        return path
    except (ValueError, OSError, TypeError):
        _fail("ENVIRONMENT_PATH")


def _safe_member(name, *, runtime=False):
    _path(name)
    parts = name.split("/")
    if (any(_alias(part).endswith((".pth", "._pth")) for part in parts)
            or any(_alias(part).split(".")[0] in ("sitecustomize", "usercustomize") for part in parts)
            or any(_alias(part) == "pyvenv.cfg" for part in parts)):
        if not (runtime and name == "python311._pth"):
            _fail("ENVIRONMENT_IMPORT_HOOK")
    return name


@dataclass(frozen=True)
class EnvironmentInput:
    component_id: str
    path: Path


@dataclass(frozen=True)
class EnvironmentSource:
    component_id: str
    kind: str
    sha256: str
    size_bytes: int


@dataclass(frozen=True)
class EnvironmentFile:
    path: str
    sha256: str
    size_bytes: int
    component_id: str
    member: str
    source_sha256: str
    source_size_bytes: int
    derived_bytes: bytes | None = field(default=None, repr=False)

    def wire(self):
        return {"path": self.path, "sha256": self.sha256, "size_bytes": self.size_bytes,
                "component_id": self.component_id, "member": self.member,
                "source_sha256": self.source_sha256, "source_size_bytes": self.source_size_bytes,
                "derived": self.derived_bytes is not None}


@dataclass(frozen=True)
class EnvironmentDistribution:
    name: str
    version: str
    metadata_path: str
    record_path: str
    metadata_sha256: str
    record_sha256: str
    source_record_sha256: str
    data_paths: tuple[str, ...] = ()

    def wire(self):
        result = dict(vars(self))
        if self.data_paths:
            result["data_paths"] = list(self.data_paths)
        else:
            result.pop("data_paths", None)
        return result


@dataclass(frozen=True)
class EnvironmentRecipe:
    contract_digest: str
    python_version: str
    sources: tuple[EnvironmentSource, ...]
    files: tuple[EnvironmentFile, ...]
    directories: tuple[str, ...]
    distributions: tuple[EnvironmentDistribution, ...]
    contract: EngineBootstrapContract = field(repr=False)
    components: tuple[EngineComponent, ...] = field(repr=False)

    def wire(self):
        return {"schema_version": 1, "strategy": "offline_embedded",
                "contract_digest": self.contract_digest, "python_version": self.python_version,
                "sources": [dict(vars(source)) for source in self.sources],
                "files": [file.wire() for file in self.files], "directories": list(self.directories),
                "distributions": [distribution.wire() for distribution in self.distributions],
                "interpreter_verified": False, "activated": False}

    @property
    def digest(self):
        return canonical_digest(self.wire())

    def tree(self):
        return {"files": {file.path: {"sha256": file.sha256, "size_bytes": file.size_bytes}
                          for file in self.files}, "directories": list(self.directories)}

    @property
    def tree_digest(self):
        return canonical_digest(self.tree())

    @property
    def python_paths(self):
        """Exact CPython-source partition; wheel data can never claim these files."""
        return tuple(sorted(file.path for file in self.files
                            if file.component_id == self.contract.python.component_id
                            and file.path.startswith("runtime/")))


@dataclass(frozen=True)
class EnvironmentReceipt:
    root: Path
    recipe_digest: str
    contract_digest: str
    tree_digest: str
    interpreter_verified: bool = False
    activated: bool = False


@dataclass(frozen=True)
class EnvironmentMaterialization:
    receipt: EnvironmentReceipt
    owner: EnvironmentStageOwner

    @property
    def root(self):
        return self.receipt.root


def _receipt(recipe, root):
    return EnvironmentReceipt(root, recipe.digest, recipe.contract_digest, recipe.tree_digest)


def _hash_stream(stream, expected_size=None, *, maximum=MAX_ENVIRONMENT_BYTES, cancel=None):
    stream.seek(0)
    digest, size = hashlib.sha256(), 0
    limit = maximum if expected_size is None else min(maximum, expected_size)
    while True:
        _guard(cancel)
        # Read one byte past the bound to prove EOF without allocating a
        # full chunk for each small file or for the final read.
        chunk = stream.read(min(CHUNK_BYTES, limit + 1 - size))
        if not chunk:
            break
        size += len(chunk)
        if size > limit:
            _fail("ENVIRONMENT_SOURCE_CHANGED")
        digest.update(chunk)
    if expected_size is not None and size != expected_size:
        _fail("ENVIRONMENT_SOURCE_CHANGED")
    return digest.hexdigest(), size


class EnvironmentInputsLease:
    def __init__(self, sources, inputs):
        self.sources = sources
        self.readers, self.children = {}, []
        self.lock = threading.Lock()
        try:
            if (type(inputs) is not tuple or len(inputs) != len(sources)
                    or any(type(item) is not EnvironmentInput for item in inputs)):
                _fail("ENVIRONMENT_INPUTS")
            paths = {item.component_id: _absolute(item.path) for item in inputs}
            if len(paths) != len(inputs) or set(paths) != {source.component_id for source in sources}:
                _fail("ENVIRONMENT_INPUTS")
            for source in sources:
                reader = _open_wheel(paths[source.component_id])
                self.readers[source.component_id] = reader
                if reader.size != source.size_bytes:
                    _fail("ENVIRONMENT_SOURCE_CHANGED")
        except BaseException as error:
            self.children.extend(getattr(error, "retained_owners", ()))
            if not self.retry_cleanup():
                raise EnvironmentError("ENVIRONMENT_INPUT_CLEANUP", retained_owners=(self,)) from None
            raise
        self.paths = paths

    @property
    def cleanup_pending(self):
        return bool(self.readers or self.children)

    def retain(self):
        with _owners_lock:
            _owners[id(self)] = self

    def retry_cleanup(self):
        with self.lock:
            for child in tuple(self.children):
                if not child.retry_cleanup():
                    self.retain()
                    return False
                self.children.remove(child)
            for component_id, reader in tuple(self.readers.items()):
                if not reader.retry_cleanup():
                    self.retain()
                    return False
                del self.readers[component_id]
            with _owners_lock:
                _owners.pop(id(self), None)
            return True


def _sources(contract, components):
    validate_contract(contract, components)
    if (contract.python.environment_strategy != "offline_embedded"
            or contract.service.bundled_distributions):
        _fail("ENVIRONMENT_STRATEGY_UNSUPPORTED")
    by_id = {component.id: component for component in components}
    python = by_id[contract.python.component_id]
    if PurePosixPath(urlsplit(python.url).path).suffix.casefold() != ".zip":
        _fail("ENVIRONMENT_EMBEDDED_ZIP_REQUIRED")
    return tuple(sorted((EnvironmentSource(python.id, "embedded_zip", python.sha256, python.size_bytes),
                         *(EnvironmentSource(by_id[wheel.component_id].id, "wheel",
                             by_id[wheel.component_id].sha256, by_id[wheel.component_id].size_bytes)
                           for wheel in contract.wheels)), key=lambda item: item.component_id))


def _target(contract):
    environment = dict(contract.python.marker_environment)
    return WheelTarget(contract.python.version, environment["platform_release"], environment["platform_version"])


def _check_stdlib_zip(source, size, cancel):
    if size > MAX_STDLIB_ZIP_BYTES:
        _fail("ENVIRONMENT_STDLIB_LIMIT")
    count, offset = _central_directory(source, size)
    with zipfile.ZipFile(source) as archive:
        members = _members(archive, count, offset)
        if sum(entry.file_size for _, _, entry in members) > MAX_STDLIB_INFLATED_BYTES:
            _fail("ENVIRONMENT_STDLIB_LIMIT")
        for name, directory, entry in members:
            _safe_member(name)
            if not directory:
                with archive.open(entry) as member:
                    _hash_stream(member, entry.file_size, maximum=MAX_STDLIB_INFLATED_BYTES, cancel=cancel)


def _directories(files):
    nodes, directories = {}, {"runtime", "site"}
    for file in files:
        _path(file.path)
        parts = file.path.split("/")
        for index in range(1, len(parts) + 1):
            name = "/".join(parts[:index])
            directory = index < len(parts)
            key = _alias(name)
            previous = nodes.get(key)
            if previous is not None and (previous != (name, directory) or not directory):
                _fail("ENVIRONMENT_ALIAS")
            nodes[key] = (name, directory)
            if directory:
                directories.add(name)
    if len(nodes) > MAX_ENVIRONMENT_FILES or sum(file.size_bytes for file in files) > MAX_ENVIRONMENT_BYTES:
        _fail("ENVIRONMENT_SIZE_LIMIT")
    return tuple(sorted(directories))


def _derived_file(file, content):
    return EnvironmentFile(file.path, hashlib.sha256(content).hexdigest(), len(content), file.component_id,
                           file.member, file.source_sha256, file.source_size_bytes, content)


def _project_wheel_member(member, stem, archive):
    """Apply only fixed wheel install schemes to admitted original members."""
    _safe_member(member.path)
    parts = member.path.split("/")
    if not parts[0].casefold().endswith(".data"):
        return "site/" + member.path, False
    if parts[0] != stem + ".data" or len(parts) < 3 or parts[1] not in ("purelib", "platlib", "data"):
        _fail("ENVIRONMENT_WHEEL_LAYOUT")
    relative = "/".join(parts[2:])
    _safe_member(relative)
    if parts[1] != "data":
        return "site/" + relative, False
    # The byte gate and this projection share a fixed inert-data policy. Repeat
    # admission against the same pinned archive, including executable ZIP modes.
    from .engine_wheels import _validate_data_payload, WHEEL_DATA_PREFIX_BYTES
    if type(WHEEL_DATA_PREFIX_BYTES) is not int or not 0 < WHEEL_DATA_PREFIX_BYTES <= 64:
        _fail("ENVIRONMENT_DATA_POLICY")
    entry = archive.getinfo(member.path)
    with archive.open(entry) as source:
        prefix = source.read(WHEEL_DATA_PREFIX_BYTES)
    _validate_data_payload(relative, prefix, mode=entry.external_attr >> 16)
    return "runtime/" + relative, True


def _derive(contract, components, lease, cancel):
    _guard(cancel)
    files, distributions = [], []
    by_id = {component.id: component for component in components}
    embedded = by_id[contract.python.component_id]
    reader = lease.readers[embedded.id]
    if _hash_stream(reader, embedded.size_bytes, cancel=cancel)[0] != embedded.sha256:
        _fail("ENVIRONMENT_SOURCE_CHANGED")
    count, offset = _central_directory(reader, reader.size)
    original = {}
    with zipfile.ZipFile(reader) as archive:
        for name, directory, entry in _members(archive, count, offset):
            _safe_member(name, runtime=True)
            if directory:
                continue
            with archive.open(entry) as member:
                digest, size = _hash_stream(member, entry.file_size, cancel=cancel)
            original[name] = (digest, size)
            file = EnvironmentFile("runtime/" + name, digest, size, embedded.id, name, digest, size)
            if name == "python311._pth":
                file = _derived_file(file, PATH_CONFIG)
            if name == "python311.zip":
                with archive.open(entry) as member:
                    _check_stdlib_zip(member, entry.file_size, cancel)
            files.append(file)
    python = contract.python
    python_terms = tuple(license.terms_file for license in contract.licenses
                         if license.terms_file.component_id == embedded.id)
    for item in (python.executable, *python.stdlib_files, *python.native_files, *python_terms):
        relative = str(PurePosixPath(item.path).relative_to(embedded.destination))
        if original.get(relative) != (item.sha256, item.size_bytes):
            _fail("ENVIRONMENT_PYTHON_FILE_CHANGED")
    relative_executable = str(PurePosixPath(python.executable.path).relative_to(embedded.destination))
    if relative_executable != "python.exe" or not {"python.exe", "python311.dll", "python311.zip", "python311._pth"} <= original.keys():
        _fail("ENVIRONMENT_RUNTIME_LAYOUT")
    target = _target(contract)
    validate_descriptor_closure(contract.wheels, (), contract.roots, target)
    terms_by_source = {}
    for license in contract.licenses:
        terms = license.terms_file
        terms_by_source.setdefault(terms.component_id, []).append(terms)
    for descriptor in sorted(contract.wheels, key=lambda item: item.name):
        _guard(cancel)
        component = by_id[descriptor.component_id]
        spec = WheelSpec(descriptor.filename, component.sha256, component.size_bytes,
                         descriptor.name, descriptor.version, descriptor.metadata_sha256,
                         descriptor.wheel_metadata_sha256, descriptor.record_sha256)
        try:
            admitted = admit_wheel(lease.paths[component.id], spec, descriptor=descriptor, target=target, cancel=cancel)
        except WheelValidationError as error:
            lease.children.extend(error.retained_owners)
            raise
        try:
            admit_wheel_terms(admitted, tuple(
                WheelFile(wheel_terms_member(terms, component), terms.size_bytes, terms.sha256)
                for terms in terms_by_source.get(component.id, ())))
        except WheelValidationError:
            _fail("ENVIRONMENT_WHEEL_TERMS_CHANGED")
        records = [member for member in admitted.files if len(member.path.split("/")) == 2
                   and member.path.split("/")[0].endswith(".dist-info")
                   and member.path.split("/")[1] == "RECORD"]
        if len(records) != 1:
            _fail("ENVIRONMENT_WHEEL_RECORD")
        record_member = records[0]
        stem = record_member.path.split("/")[0][:-len(".dist-info")]
        mapped, record, data_paths = [], None, []
        reader = lease.readers[component.id]
        reader.seek(0)
        with zipfile.ZipFile(reader) as source:
            for member in admitted.files:
                destination, data = _project_wheel_member(member, stem, source)
                file = EnvironmentFile(destination, member.sha256, member.size_bytes,
                                       component.id, member.path, member.sha256, member.size_bytes)
                if member.path == record_member.path:
                    record = file
                if data:
                    data_paths.append(file.path)
                mapped.append(file)
        _directories(mapped)
        output = io.StringIO(newline="")
        writer = csv.writer(output, lineterminator="\n")
        for file in sorted(mapped, key=lambda item: item.path):
            if file.path in data_paths:
                path = "../runtime/" + file.path[len("runtime/"):]
            elif file.path.startswith("site/"):
                path = file.path[len("site/"):]
            else:
                _fail("ENVIRONMENT_WHEEL_RECORD")
            if file is record:
                writer.writerow((path, "", ""))
            else:
                encoded = base64.urlsafe_b64encode(bytes.fromhex(file.sha256)).decode().rstrip("=")
                writer.writerow((path, "sha256=" + encoded, file.size_bytes))
        derived_record = _derived_file(record, output.getvalue().encode("utf-8"))
        mapped = [derived_record if file is record else file for file in mapped]
        metadata = next(file for file in mapped if file.path == record.path[:-len("RECORD")] + "METADATA")
        distributions.append(EnvironmentDistribution(descriptor.name, descriptor.version, metadata.path,
                             record.path, metadata.sha256, derived_record.sha256, record.source_sha256,
                             tuple(sorted(data_paths))))
        files.extend(mapped)
    for reader in lease.readers.values():
        reader.assert_identity()
    files = tuple(sorted(files, key=lambda item: item.path))
    recipe = EnvironmentRecipe(contract_digest(contract), python.version, lease.sources, files,
                               _directories(files), tuple(distributions), contract, components)
    if (sum(len(file.derived_bytes or b"") for file in files) > MAX_GENERATED_BYTES
            or len(json.dumps(recipe.wire(), sort_keys=True).encode()) > MAX_RECIPE_BYTES):
        _fail("ENVIRONMENT_RECIPE_LIMIT")
    _guard(cancel)
    return recipe


def derive_environment_recipe(contract, components, *, inputs, cancel=None):
    """Derive only from validated catalog metadata and pinned actual source bytes."""
    sources = _sources(contract, components)
    lease = EnvironmentInputsLease(sources, inputs)
    try:
        return _derive(contract, components, lease, cancel)
    except EnvironmentError:
        raise
    except (ValueError, OSError, RuntimeError, zipfile.BadZipFile) as error:
        retained = getattr(error, "retained_owners", ())
        lease.children.extend(item for item in retained if item not in lease.children)
        raise EnvironmentError("ENVIRONMENT_SOURCE_ADMISSION", retained_owners=retained) from None
    finally:
        if not lease.retry_cleanup():
            raise EnvironmentError("ENVIRONMENT_INPUT_CLEANUP", retained_owners=(lease,)) from None


class _UnicodeString(ctypes.Structure):
    _fields_ = [("length", wintypes.USHORT), ("maximum", wintypes.USHORT), ("buffer", wintypes.LPWSTR)]


class _ObjectAttributes(ctypes.Structure):
    _fields_ = [("length", wintypes.ULONG), ("root", wintypes.HANDLE),
                ("name", ctypes.POINTER(_UnicodeString)), ("attributes", wintypes.ULONG),
                ("security", wintypes.LPVOID), ("quality", wintypes.LPVOID)]


class _IoStatus(ctypes.Structure):
    _fields_ = [("status", ctypes.c_void_p), ("information", ctypes.c_size_t)]


def _environment_api():
    """NtCreateFile atomically creates and pins a new directory relative to its parent."""
    api = _wheel_api()
    api.WriteFile.argtypes = api.ReadFile.argtypes
    api.WriteFile.restype = wintypes.BOOL
    api.FlushFileBuffers.argtypes = [wintypes.HANDLE]
    api.FlushFileBuffers.restype = wintypes.BOOL
    api.SetFileInformationByHandle.argtypes = [wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD]
    api.SetFileInformationByHandle.restype = wintypes.BOOL
    native = ctypes.WinDLL("ntdll", use_last_error=True)
    native.NtCreateFile.argtypes = [ctypes.POINTER(wintypes.HANDLE), wintypes.DWORD,
        ctypes.POINTER(_ObjectAttributes), ctypes.POINTER(_IoStatus), ctypes.c_void_p,
        wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD]
    native.NtCreateFile.restype = ctypes.c_long
    api.NtCreateFile = native.NtCreateFile
    return api


def _information(api, handle, *, directory=False):
    info = _DirectoryInformation()
    if (not api.GetFileInformationByHandle(handle, ctypes.byref(info))
            or bool(info.attributes & 0x10) != directory or info.attributes & 0x400
            or not directory and info.links != 1):
        _fail("ENVIRONMENT_NODE_CHANGED")
    return info


def _identity(info):
    return info.volume, (info.index_high << 32) | info.index_low


def _create_directory(api, parent, name):
    _path(name)
    if "/" in name:
        _fail("ENVIRONMENT_PATH")
    text = ctypes.create_unicode_buffer(name, len(name.encode("utf-16-le")) // 2 + 1)
    unicode = _UnicodeString(len(name.encode("utf-16-le")), len(name.encode("utf-16-le")) + 2,
                             ctypes.cast(text, wintypes.LPWSTR))
    attributes = _ObjectAttributes(ctypes.sizeof(_ObjectAttributes), parent,
                                   ctypes.pointer(unicode), 0x40, None, None)
    output, status = wintypes.HANDLE(), _IoStatus()
    result = api.NtCreateFile(ctypes.byref(output), 0x100000 | 0x81, ctypes.byref(attributes),
                              ctypes.byref(status), None, 0x10, 0x1, 2,
                              0x1 | 0x20 | 0x00200000, None, 0)
    if result < 0 or output.value in (None, ctypes.c_void_p(-1).value):
        _fail("ENVIRONMENT_STAGE_EXISTS" if result & 0xFFFFFFFF == 0xC0000035
              else "ENVIRONMENT_DIRECTORY_CREATE")
    return RecoveryHandle(api, output.value)


def _open_directory(api, path):
    handle = api.CreateFileW(str(path), 0x81, 0x1, None, 3, 0x00200000 | 0x02000000, None)
    if handle in (None, ctypes.c_void_p(-1).value):
        _fail("ENVIRONMENT_NODE_CHANGED")
    return RecoveryHandle(api, handle)


def _open_leaf(api, path, *, delete=False):
    handle = api.CreateFileW(str(path), 0x80000000 | (0x10000 if delete else 0),
                             0 if delete else 0x1, None, 3, 0x00200000, None)
    if handle in (None, ctypes.c_void_p(-1).value):
        _fail("ENVIRONMENT_NODE_CHANGED")
    reader = WheelReadOwner(api)
    reader.handle = handle
    try:
        info = _information(api, handle)
        reader.size = (info.size_high << 32) | info.size_low
        reader.identity = _native_identity(info)
        return reader
    except BaseException:
        if not reader.retry_cleanup():
            raise EnvironmentError("ENVIRONMENT_READ_CLEANUP", retained_owners=(reader,)) from None
        raise


def _enumerate(root, cancel):
    files, directories = set(), set()
    pending = [(root, "")]
    while pending:
        path, prefix = pending.pop()
        _guard(cancel)
        with os.scandir(path) as entries:
            for entry in entries:
                name = prefix + entry.name
                _path(name)
                if len(files) + len(directories) >= MAX_ENVIRONMENT_FILES:
                    _fail("ENVIRONMENT_SIZE_LIMIT")
                info = entry.stat(follow_symlinks=False)
                if getattr(info, "st_file_attributes", 0) & 0x400 or entry.is_symlink():
                    _fail("ENVIRONMENT_NODE_CHANGED")
                if entry.is_dir(follow_symlinks=False):
                    directories.add(name)
                    pending.append((Path(entry.path), name + "/"))
                elif entry.is_file(follow_symlinks=False):
                    files.add(name)
                else:
                    _fail("ENVIRONMENT_NODE_CHANGED")
    return files, directories


class EnvironmentLease:
    """Read-only whole-environment admission retained through owned process exit."""
    def __init__(self, root, *, recipe=None):
        self.root, self.recipe = root, recipe
        self.receipt = _receipt(recipe, root) if recipe is not None else None
        self.readers, self.directories, self.children = {}, {}, []
        self.parents = None
        self.lock = threading.Lock()
        self.closing = False

    @property
    def cleanup_pending(self):
        return bool(self.readers or self.directories or self.children or self.parents is not None)

    def retain(self):
        with _owners_lock:
            _owners[id(self)] = self

    def retry_cleanup(self):
        with self.lock:
            self.closing = True
            for child in tuple(self.children):
                if not child.retry_cleanup():
                    self.retain()
                    return False
                self.children.remove(child)
            for name, reader in tuple(self.readers.items()):
                if not reader.retry_cleanup():
                    self.retain()
                    return False
                del self.readers[name]
            for name, pin in tuple(self.directories.items()):
                if not pin.retry_cleanup():
                    self.retain()
                    return False
                del self.directories[name]
            if self.parents is not None:
                if not self.parents.retry_cleanup():
                    self.retain()
                    return False
                self.parents = None
            with _owners_lock:
                _owners.pop(id(self), None)
            return True

    def close(self):
        if not self.retry_cleanup():
            raise EnvironmentError("ENVIRONMENT_READ_CLEANUP", retained_owners=(self,))

    def verify(self, *, cancel=None):
        if self.recipe is None or self.closing or not self.cleanup_pending:
            _fail("ENVIRONMENT_LEASE_CLOSED")
        expected = {file.path: (file.sha256, file.size_bytes) for file in self.recipe.files}
        _verify_open(self, expected, set(self.recipe.directories), cancel=cancel)
        return self.receipt


def _verify_open(lease, expected, directories, *, cancel=None):
    if (set(lease.readers) != set(expected) or set(lease.directories) != directories | {""}
            or any(reader.handle is None for reader in lease.readers.values())
            or any(pin.handle is None for pin in lease.directories.values())):
        _fail("ENVIRONMENT_LEASE_CLOSED")
    if _enumerate(lease.root, cancel) != (set(expected), directories):
        _fail("ENVIRONMENT_INVENTORY_CHANGED")
    for name, reader in lease.readers.items():
        _guard(cancel)
        if _hash_stream(reader, expected[name][1], cancel=cancel) != expected[name]:
            _fail("ENVIRONMENT_FILE_CHANGED")
        reader.assert_identity()
    if _enumerate(lease.root, cancel) != (set(expected), directories):
        _fail("ENVIRONMENT_INVENTORY_CHANGED")


def _open_catalog(root, expected, directories, *, recipe=None, identities=None, cancel=None):
    lease = EnvironmentLease(root, recipe=recipe)
    api = _environment_api()
    try:
        lease.parents = _recovery_pins(root.parent, api)
        for name in ("", *sorted(directories, key=lambda value: (value.count("/"), value))):
            _guard(cancel)
            pin = _open_directory(api, root / name)
            lease.directories[name] = pin
            info = _information(api, pin.handle, directory=True)
            if identities is not None and _identity(info) != identities["directories"][name]:
                _fail("ENVIRONMENT_NODE_CHANGED")
        if _enumerate(root, cancel) != (set(expected), set(directories)):
            _fail("ENVIRONMENT_INVENTORY_CHANGED")
        for name in sorted(expected):
            _guard(cancel)
            reader = _open_leaf(api, root / name)
            lease.readers[name] = reader
            if identities is not None and _identity(_information(api, reader.handle)) != identities["files"][name]:
                _fail("ENVIRONMENT_NODE_CHANGED")
        _verify_open(lease, expected, set(directories), cancel=cancel)
        return lease
    except BaseException as error:
        lease.children.extend(getattr(error, "retained_owners", ()))
        if not lease.retry_cleanup():
            raise EnvironmentError("ENVIRONMENT_READ_CLEANUP", retained_owners=(lease,)) from None
        raise


def open_environment(recipe, root, *, inputs, cancel=None):
    """Pin exact admitted destination bytes; never authorize stage deletion."""
    if type(recipe) is not EnvironmentRecipe:
        _fail("ENVIRONMENT_RECIPE")
    root = _absolute(root)
    sources = EnvironmentInputsLease(_sources(recipe.contract, recipe.components), inputs)
    try:
        if _derive(recipe.contract, recipe.components, sources, cancel) != recipe:
            _fail("ENVIRONMENT_RECIPE_CHANGED")
        expected = {file.path: (file.sha256, file.size_bytes) for file in recipe.files}
        lease = _open_catalog(root, expected, set(recipe.directories), recipe=recipe, cancel=cancel)
        lease.children.append(sources)
        return lease
    except BaseException:
        if not sources.retry_cleanup():
            raise EnvironmentError("ENVIRONMENT_INPUT_CLEANUP", retained_owners=(sources,)) from None
        raise


def admit_environment(recipe, root, *, inputs, cancel=None):
    lease = open_environment(recipe, root, inputs=inputs, cancel=cancel)
    try:
        return lease.receipt
    finally:
        lease.close()


class _OwnedFile:
    def __init__(self, api, path, identity, stream):
        self.api, self.path, self.identity, self.stream = api, path, identity, stream
        self.expected = None

    def finish(self, expected=None, *, cancel=None):
        if self.stream is None:
            return True
        if _identity(_information(self.api, self.stream.handle)) != self.identity:
            _fail("ENVIRONMENT_NODE_CHANGED")
        actual = _hash_stream(self.stream, self.stream.size, cancel=cancel)
        self.stream.assert_identity()
        if expected is not None and actual != expected:
            _fail("ENVIRONMENT_FILE_CHANGED")
        self.expected = actual
        if not self.stream.retry_cleanup():
            return False
        self.stream = None
        return True


class _DeleteFile:
    def __init__(self, reader, name):
        self.reader, self.name, self.disposed = reader, name, False

    @property
    def cleanup_pending(self):
        return self.reader.cleanup_pending

    def retry_cleanup(self):
        return self.reader.retry_cleanup()


class _DeleteDirectory:
    def __init__(self, pin, name):
        self.pin, self.name, self.disposed = pin, name, False

    @property
    def cleanup_pending(self):
        return self.pin.cleanup_pending

    def retry_cleanup(self):
        return self.pin.retry_cleanup()


def _wait_directory_delete(deadline):
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        return False
    time.sleep(min(.01, remaining))
    return time.monotonic() < deadline


def _open_directory_delete(api, path, deadline):
    while True:
        handle = api.CreateFileW(str(path), 0x10000 | 0x81,
                                 0, None, 3, 0x00200000 | 0x02000000, None)
        if handle not in (None, ctypes.c_void_p(-1).value):
            return handle
        if ctypes.get_last_error() != 32 or not _wait_directory_delete(deadline):
            _fail("ENVIRONMENT_DELETE_BUSY")


def _dispose(api, handle, *, directory_identity=None, deadline=None):
    disposition = ctypes.c_ubyte(1)
    while True:
        if (directory_identity is not None
                and _identity(_information(api, handle, directory=True)) != directory_identity):
            _fail("ENVIRONMENT_NODE_CHANGED")
        if api.SetFileInformationByHandle(handle, 4, ctypes.byref(disposition), ctypes.sizeof(disposition)):
            return
        # Closed child handles can still leave native deletion pending briefly.
        # Retry only the already-owned directory handle; never delete its contents.
        if (directory_identity is None or deadline is None or ctypes.get_last_error() != 145
                or not _wait_directory_delete(deadline)):
            _fail("ENVIRONMENT_DELETE_BUSY")


class EnvironmentStageOwner:
    """Original native IDs authorize exact cleanup of only this exclusive stage."""
    def __init__(self, root, inputs):
        self.root, self.inputs = root, inputs
        self.api = _environment_api()
        self.parents = None
        self.directories, self.directory_ids, self.files = {}, {}, {}
        self.pending, self.resources = [], []
        self.deleted = False
        self.lock = threading.Lock()
        try:
            self.parents = _recovery_pins(root.parent, self.api)
            pin = _create_directory(self.api, self.parents.handles[-1].handle, root.name)
            self.directories[""] = pin
            self.directory_ids[""] = _identity(_information(self.api, pin.handle, directory=True))
        except BaseException as error:
            self.resources.extend(getattr(error, "retained_owners", ()))
            # No stage is owned if exclusive directory creation did not succeed.
            if "" not in self.directories:
                self.deleted = True
            self.retain()
            raise EnvironmentError(getattr(error, "code", "ENVIRONMENT_STAGE_CREATE"),
                                   retained_owners=(self,)) from None

    @property
    def cleanup_pending(self):
        return not self.deleted or bool(self.parents or self.resources or self.pending)

    def retain(self):
        with _owners_lock:
            _owners[id(self)] = self

    def create_directories(self, names, cancel):
        for name in sorted(names, key=lambda value: (value.count("/"), value)):
            _guard(cancel)
            parent, _, leaf = name.rpartition("/")
            pin = _create_directory(self.api, self.directories[parent].handle, leaf)
            self.directories[name] = pin
            self.directory_ids[name] = _identity(_information(self.api, pin.handle, directory=True))

    def create_file(self, file):
        handle = self.api.CreateFileW(str(self.root / file.path), 0x80000000 | 0x40000000,
                                      0x1, None, 1, 0x00200000, None)
        if handle in (None, ctypes.c_void_p(-1).value):
            _fail("ENVIRONMENT_OUTPUT_EXISTS")
        reader = WheelReadOwner(self.api)
        reader.handle = handle
        owned = _OwnedFile(self.api, file.path, None, reader)
        self.files[file.path] = owned
        info = _information(self.api, handle)
        owned.identity = _identity(info)
        reader.identity = _native_identity(info)
        return owned

    def write(self, owned, member, file, cancel):
        digest, size = hashlib.sha256(), 0
        while chunk := member.read(CHUNK_BYTES):
            _guard(cancel)
            size += len(chunk)
            if size > file.size_bytes:
                _fail("ENVIRONMENT_FILE_CHANGED")
            buffer, count = ctypes.create_string_buffer(chunk), wintypes.DWORD()
            if (not self.api.WriteFile(owned.stream.handle, buffer, len(chunk), ctypes.byref(count), None)
                    or count.value != len(chunk)):
                _fail("ENVIRONMENT_WRITE")
            digest.update(chunk)
        if size != file.size_bytes or digest.hexdigest() != file.sha256:
            _fail("ENVIRONMENT_FILE_CHANGED")
        if not self.api.FlushFileBuffers(owned.stream.handle):
            _fail("ENVIRONMENT_WRITE")
        info = _information(self.api, owned.stream.handle)
        owned.stream.size = (info.size_high << 32) | info.size_low
        owned.stream.identity = _native_identity(info)
        if not owned.finish((file.sha256, file.size_bytes), cancel=cancel):
            _fail("ENVIRONMENT_WRITE_CLEANUP")

    def identities(self):
        return {"directories": dict(self.directory_ids),
                "files": {name: owned.identity for name, owned in self.files.items()}}

    def release_pins(self):
        """Release native resources without deleting bytes or forgetting owned IDs."""
        with self.lock:
            try:
                for resource in tuple(self.resources):
                    if not resource.retry_cleanup():
                        self.retain()
                        return False
                    self.resources.remove(resource)
                if self.pending:
                    # A delete-pending handle must finish its existing exact cleanup.
                    self.retain()
                    return False
                if self.inputs is not None:
                    if not self.inputs.retry_cleanup():
                        self.retain()
                        return False
                    self.inputs = None
                for owned in self.files.values():
                    if owned.stream is not None:
                        info = _information(self.api, owned.stream.handle)
                        owned.stream.size = (info.size_high << 32) | info.size_low
                        owned.stream.identity = _native_identity(info)
                        if not owned.finish():
                            self.retain()
                            return False
                for name, pin in tuple(self.directories.items()):
                    if not pin.retry_cleanup():
                        self.retain()
                        return False
                    del self.directories[name]
                if self.parents is not None:
                    if not self.parents.retry_cleanup():
                        self.retain()
                        return False
                    self.parents = None
                return True
            except (EnvironmentError, ValueError, OSError, RuntimeError):
                self.retain()
                return False

    def retry_cleanup(self):
        with self.lock:
            try:
                for resource in tuple(self.resources):
                    if not resource.retry_cleanup():
                        self.retain()
                        return False
                    self.resources.remove(resource)
                if self.inputs is not None:
                    if not self.inputs.retry_cleanup():
                        self.retain()
                        return False
                    self.inputs = None
                for pending in tuple(self.pending):
                    if not pending.retry_cleanup():
                        self.retain()
                        return False
                    self.pending.remove(pending)
                    if pending.disposed:
                        if isinstance(pending, _DeleteFile):
                            self.files.pop(pending.name, None)
                        else:
                            self.directory_ids.pop(pending.name, None)
                            if pending.name == "":
                                self.deleted = True
                if not self.deleted:
                    if self.parents is None:
                        self.parents = _recovery_pins(self.root.parent, self.api)
                    for name, pin in self.directories.items():
                        if name not in self.directory_ids:
                            self.directory_ids[name] = _identity(_information(self.api, pin.handle, directory=True))
                    for owned in self.files.values():
                        if owned.stream is not None:
                            info = _information(self.api, owned.stream.handle)
                            if owned.identity is None:
                                owned.identity = _identity(info)
                            owned.stream.size = (info.size_high << 32) | info.size_low
                            owned.stream.identity = _native_identity(info)
                            if not owned.finish():
                                self.retain()
                                return False
                    expected = {name: owned.expected for name, owned in self.files.items()}
                    admission = _open_catalog(self.root, expected, set(self.directory_ids) - {""},
                                              identities=self.identities())
                    try:
                        # A preserved stage can be re-opened after release_pins.
                        # Keep every re-admitted directory pinned through deletion.
                        for name, pin in tuple(admission.directories.items()):
                            if name not in self.directories:
                                self.directories[name] = pin
                                del admission.directories[name]
                        admission.close()
                    except EnvironmentError:
                        self.resources.append(admission)
                        raise
                    for name, owned in tuple(self.files.items()):
                        reader = _open_leaf(self.api, self.root / name, delete=True)
                        pending = _DeleteFile(reader, name)
                        self.pending.append(pending)
                        if (_identity(_information(self.api, reader.handle)) != owned.identity
                                or _hash_stream(reader, reader.size) != owned.expected):
                            _fail("ENVIRONMENT_NODE_CHANGED")
                        _dispose(self.api, reader.handle)
                        pending.disposed = True
                        if not pending.retry_cleanup():
                            self.retain()
                            return False
                        self.pending.remove(pending)
                        del self.files[name]
                    # One retry budget covers the whole directory cleanup phase.
                    deadline = time.monotonic() + DIRECTORY_DELETE_RETRY_SECONDS
                    for name in sorted(self.directory_ids, key=lambda value: (-(value.count("/") + bool(value)), value)):
                        pin = self.directories.pop(name, None)
                        if pin is not None and not pin.retry_cleanup():
                            self.directories[name] = pin
                            self.retain()
                            return False
                        handle = _open_directory_delete(self.api, self.root / name, deadline)
                        pending = _DeleteDirectory(RecoveryHandle(self.api, handle), name)
                        self.pending.append(pending)
                        if _identity(_information(self.api, handle, directory=True)) != self.directory_ids[name]:
                            _fail("ENVIRONMENT_NODE_CHANGED")
                        _dispose(self.api, handle, directory_identity=self.directory_ids[name], deadline=deadline)
                        pending.disposed = True
                        if not pending.retry_cleanup():
                            self.retain()
                            return False
                        self.pending.remove(pending)
                        del self.directory_ids[name]
                        if name == "":
                            self.deleted = True
                if self.parents is not None:
                    if not self.parents.retry_cleanup():
                        self.retain()
                        return False
                    self.parents = None
                with _owners_lock:
                    _owners.pop(id(self), None)
                return True
            except (EnvironmentError, ValueError, OSError, RuntimeError) as error:
                self.resources.extend(item for item in getattr(error, "retained_owners", ())
                                      if item is not self and item not in self.resources)
                self.retain()
                return False


def materialize_environment(recipe, inputs, *, stage, cancel=None, disk_probe=None):
    """Re-derive source proof, then copy into one exclusively owned new stage."""
    if os.name != "nt" or type(recipe) is not EnvironmentRecipe:
        _fail("ENVIRONMENT_PLATFORM_OR_RECIPE")
    stage = _absolute(stage)
    sources = _sources(recipe.contract, recipe.components)
    lease = EnvironmentInputsLease(sources, inputs)
    owner = None
    try:
        fresh = _derive(recipe.contract, recipe.components, lease, cancel)
        if fresh != recipe:
            _fail("ENVIRONMENT_RECIPE_CHANGED")
        free = (disk_probe or (lambda path: shutil.disk_usage(path).free))(stage.parent)
        if type(free) is not int or free < sum(file.size_bytes for file in recipe.files) + DISK_RESERVE_BYTES:
            _fail("ENVIRONMENT_DISK_SPACE")
        _guard(cancel)
        owner = EnvironmentStageOwner(stage, lease)
        owner.create_directories(recipe.directories, cancel)
        files_by_source = {}
        for file in recipe.files:
            files_by_source.setdefault(file.component_id, []).append(file)
        for component_id, files in files_by_source.items():
            with zipfile.ZipFile(lease.readers[component_id]) as archive:
                for file in files:
                    _guard(cancel)
                    member = (archive.open(file.member) if file.derived_bytes is None
                              else io.BytesIO(file.derived_bytes))
                    with member:
                        owner.write(owner.create_file(file), member, file, cancel)
        admission = _open_catalog(stage, {file.path: (file.sha256, file.size_bytes) for file in recipe.files},
                                  set(recipe.directories), recipe=recipe, identities=owner.identities(), cancel=cancel)
        try:
            receipt = admission.receipt
            admission.close()
        except EnvironmentError:
            owner.resources.append(admission)
            raise
        for source in lease.readers.values():
            source.assert_identity()
        if not lease.retry_cleanup():
            _fail("ENVIRONMENT_INPUT_CLEANUP")
        owner.inputs = None
        _guard(cancel)
        return EnvironmentMaterialization(receipt, owner)
    except BaseException as error:
        if owner is not None:
            owner.resources.extend(item for item in getattr(error, "retained_owners", ())
                                   if item is not owner and item not in owner.resources)
            owner.retain()
            raise EnvironmentError(getattr(error, "code", "ENVIRONMENT_COPY"), retained_owners=(owner,)) from None
        if not lease.retry_cleanup():
            raise EnvironmentError("ENVIRONMENT_INPUT_CLEANUP", retained_owners=(lease,)) from None
        raise


class EnvironmentControlLease:
    """Fresh native control-directory pins; close never deletes its bytes."""
    def __init__(self, root):
        self.root, self.parents, self.pin, self.identity = root, None, None, None
        self.children = []
        self.lock = threading.Lock()

    @property
    def cleanup_pending(self):
        return self.parents is not None or self.pin is not None or bool(self.children)

    def retain(self):
        with _owners_lock:
            _owners[id(self)] = self

    def retry_cleanup(self):
        with self.lock:
            for child in tuple(self.children):
                if not child.retry_cleanup():
                    self.retain()
                    return False
                self.children.remove(child)
            if self.pin is not None:
                if not self.pin.retry_cleanup():
                    self.retain()
                    return False
                self.pin = None
            if self.parents is not None:
                if not self.parents.retry_cleanup():
                    self.retain()
                    return False
                self.parents = None
            with _owners_lock:
                _owners.pop(id(self), None)
            return True

    def close(self):
        if not self.retry_cleanup():
            raise EnvironmentError("ENVIRONMENT_CONTROL_CLEANUP", retained_owners=(self,))


def create_environment_control(path):
    """Atomically create/pin a fresh read-only root; grant no deletion authority."""
    if os.name != "nt":
        _fail("ENVIRONMENT_PLATFORM")
    root, api = _absolute(path), _environment_api()
    lease = EnvironmentControlLease(root)
    try:
        lease.parents = _recovery_pins(root.parent, api)
        lease.pin = _create_directory(api, lease.parents.handles[-1].handle, root.name)
        lease.identity = _identity(_information(api, lease.pin.handle, directory=True))
        return lease
    except BaseException as error:
        lease.children.extend(getattr(error, "retained_owners", ()))
        if not lease.retry_cleanup():
            raise EnvironmentError("ENVIRONMENT_CONTROL_CLEANUP", retained_owners=(lease,)) from None
        raise
