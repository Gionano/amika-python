"""Offline wheel byte admission and exact Windows CPython dependency closure.

This gate reads explicitly selected artifacts only. It never resolves versions,
extracts or installs files, or runs a wheel/interpreter/entry point. Descriptor
closure is catalog evidence; only ``admit_wheel`` proves actual wheel bytes.
"""

import base64
import csv
import ctypes
from dataclasses import dataclass
from email import errors, policy
from email.parser import BytesParser
from functools import lru_cache
import hashlib
import io
import keyword
import os
from pathlib import Path, PurePosixPath
import re
import stat
import struct
import threading
import unicodedata
import zipfile

import packaging
from packaging import markers
from packaging.requirements import InvalidRequirement, Requirement
from packaging.specifiers import InvalidSpecifier, SpecifierSet
from packaging.tags import compatible_tags, cpython_tags, parse_tag
from packaging.utils import canonicalize_name, parse_wheel_filename
from packaging.version import InvalidVersion, Version

from amika.avatar.physics import _DirectoryInformation, _directory_api

CHUNK_BYTES = 1024 * 1024
MAX_WHEEL_BYTES = 8 * 1024**3
MAX_MEMBER_BYTES = 4 * 1024**3
MAX_INFLATED_BYTES = 16 * 1024**3
MAX_ENTRIES = 50_000
MAX_CENTRAL_BYTES = 32 * 1024**2
MAX_METADATA_BYTES = 2 * 1024**2
MAX_RECORD_BYTES = 32 * 1024**2
MAX_DISTRIBUTIONS = 1024
MAX_REQUIREMENTS = 1024
MAX_TOTAL_REQUIREMENTS = 16_384
MAX_EXTRAS = 128
MAX_DYNAMIC_FIELDS = 128
MAX_IMPORT_FIELDS = 1024
MAX_WHEEL_TERMS_BYTES = 1024 * 1024
PACKAGING_MARKER_VERSION = "26.3"
_HEX = re.compile(r"[0-9a-f]{64}")
_RESERVED = re.compile(r"(?:CON|PRN|AUX|NUL|COM[1-9¹²³]|LPT[1-9¹²³])", re.I)
_TERMS_NAME = re.compile(r"(?:licen[cs]e|copying|notice|copyright)(?:[._-][A-Za-z0-9_-]+)*", re.I)
# Core Metadata 2.5 fields, including deprecated fields still defined by the
# specification. Dynamic must name another field; identity fields are forbidden.
_DYNAMIC_FIELDS = frozenset((
    "platform", "supported-platform", "summary", "description", "description-content-type",
    "keywords", "home-page", "download-url", "author", "author-email", "maintainer",
    "maintainer-email", "license", "license-expression", "license-file", "classifier",
    "requires-dist", "requires-python", "requires-external", "project-url", "provides-extra",
    "import-name", "import-namespace", "provides-dist", "obsoletes-dist", "requires",
    "provides", "obsoletes",
))
WHEEL_DATA_SUFFIXES = frozenset((
    ".py", ".pyw", ".pyi", ".pyc", ".pyo", ".pyd", ".exe", ".com", ".dll", ".so", ".dylib",
    ".bat", ".cmd", ".ps1", ".vbs", ".vbe", ".js", ".jse", ".wsf", ".wsh", ".sh",
    ".bash", ".scr", ".cpl", ".msi", ".msp", ".jar", ".class", ".zip", ".whl", ".egg",
))
WHEEL_DATA_PREFIXES = (
    b"MZ", b"\x7fELF", b"\xfe\xed\xfa\xce", b"\xce\xfa\xed\xfe",
    b"\xfe\xed\xfa\xcf", b"\xcf\xfa\xed\xfe", b"\xca\xfe\xba\xbe",
    b"\xbe\xba\xfe\xca", b"\xca\xfe\xba\xbf", b"\xbf\xba\xfe\xca",
    b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08", b"\xa7\r\r\n", b"#!",
)
WHEEL_DATA_PREFIX_BYTES = max(map(len, WHEEL_DATA_PREFIXES))
_read_owners = {}
_read_owners_lock = threading.Lock()


class WheelValidationError(ValueError):
    """Bounded diagnostic codes contain no paths, URLs or requirement text."""
    def __init__(self, code, *, retained_owners=()):
        self.code = code
        self.retained_owners = tuple(retained_owners)
        super().__init__(code)


def _fail(code):
    raise WheelValidationError(code)


def _guard(cancel):
    if cancel is not None and (cancel() if callable(cancel) else cancel.is_set()):
        _fail("WHEEL_CANCELLED")


def _wheel_api():
    from ctypes import wintypes
    api = _directory_api()
    api.ReadFile.argtypes = [wintypes.HANDLE, wintypes.LPVOID, wintypes.DWORD,
                            ctypes.POINTER(wintypes.DWORD), wintypes.LPVOID]
    api.ReadFile.restype = wintypes.BOOL
    api.SetFilePointerEx.argtypes = [wintypes.HANDLE, ctypes.c_int64,
                                   ctypes.POINTER(ctypes.c_int64), wintypes.DWORD]
    api.SetFilePointerEx.restype = wintypes.BOOL
    return api


def _native_identity(info):
    return (info.attributes, info.volume, info.index_high, info.index_low,
            info.size_high, info.size_low, info.links,
            info.written.dwLowDateTime, info.written.dwHighDateTime)


class WheelReadOwner:
    """A native source handle closes before any retained ancestry handles."""
    def __init__(self, api=None):
        self.api, self.handle, self.file = api, None, None
        self.pins = []
        self.identity = None
        self.size = 0
        self.lock = threading.Lock()

    @property
    def cleanup_pending(self):
        return self.handle is not None or self.file is not None or bool(self.pins)

    def retain(self):
        with _read_owners_lock:
            _read_owners[id(self)] = self

    def retry_cleanup(self):
        with self.lock:
            if self.file is not None:
                try:
                    self.file.close()
                except OSError:
                    self.retain()
                    return False
                self.file = None
            if self.handle is not None:
                if not self.api.CloseHandle(self.handle):
                    self.retain()
                    return False
                self.handle = None
            for handle in tuple(self.pins):
                if not self.api.CloseHandle(handle):
                    self.retain()
                    return False
                self.pins.remove(handle)
            with _read_owners_lock:
                _read_owners.pop(id(self), None)
            return True

    def assert_identity(self):
        if self.file is not None:
            info = os.fstat(self.file.fileno())
            identity = (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
        else:
            info = _DirectoryInformation()
            if not self.api.GetFileInformationByHandle(self.handle, ctypes.byref(info)):
                _fail("WHEEL_INPUT_CHANGED")
            identity = _native_identity(info)
        if identity != self.identity:
            _fail("WHEEL_INPUT_CHANGED")

    def read(self, size=-1):
        if size < 0:
            size = self.size - self.tell()
        if not 0 <= size <= MAX_CENTRAL_BYTES:
            _fail("WHEEL_LIMIT")
        if self.file is not None:
            return self.file.read(size)
        from ctypes import wintypes
        buffer, count = ctypes.create_string_buffer(size), wintypes.DWORD()
        if not self.api.ReadFile(self.handle, buffer, size, ctypes.byref(count), None):
            _fail("WHEEL_READ")
        if count.value > size:
            _fail("WHEEL_READ")
        return buffer.raw[:count.value]

    def seek(self, offset, whence=0):
        if self.file is not None:
            return self.file.seek(offset, whence)
        position = ctypes.c_int64()
        if (type(offset) is not int or whence not in (0, 1, 2)
                or not -self.size <= offset <= self.size
                or not self.api.SetFilePointerEx(self.handle, offset, ctypes.byref(position), whence)
                or not 0 <= position.value <= self.size):
            _fail("WHEEL_READ")
        return position.value

    def tell(self):
        return self.seek(0, 1)

    def seekable(self):
        return True


def _open_wheel(path):
    owner = WheelReadOwner(_wheel_api() if os.name == "nt" else None)
    try:
        if os.name != "nt":
            owner.file = path.open("rb")
            info = os.fstat(owner.file.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                _fail("WHEEL_PATH")
            owner.size = info.st_size
            owner.identity = (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
            return owner
        for parent in (*reversed(path.parent.parents), path.parent):
            handle = owner.api.CreateFileW(str(parent), 0x81, 0x1, None, 3,
                                           0x00200000 | 0x02000000, None)
            if handle in (None, ctypes.c_void_p(-1).value):
                _fail("WHEEL_PATH")
            owner.pins.append(handle)
            info = _DirectoryInformation()
            if (not owner.api.GetFileInformationByHandle(handle, ctypes.byref(info))
                    or not info.attributes & 0x10 or info.attributes & 0x400):
                _fail("WHEEL_PATH")
        handle = owner.api.CreateFileW(str(path), 0x80000000, 0x1, None, 3, 0x00200000, None)
        if handle in (None, ctypes.c_void_p(-1).value):
            _fail("WHEEL_PATH")
        owner.handle = handle
        info = _DirectoryInformation()
        if (not owner.api.GetFileInformationByHandle(handle, ctypes.byref(info))
                or info.attributes & (0x10 | 0x400) or info.links != 1):
            _fail("WHEEL_PATH")
        owner.size = (info.size_high << 32) | info.size_low
        owner.identity = _native_identity(info)
        return owner
    except BaseException:
        if not owner.retry_cleanup():
            raise WheelValidationError("WHEEL_READ_CLEANUP", retained_owners=(owner,)) from None
        raise


def _name(value):
    if not isinstance(value, str) or len(value) > 256:
        _fail("WHEEL_IDENTITY")
    try:
        return str(canonicalize_name(value, validate=True))
    except ValueError:
        _fail("WHEEL_IDENTITY")


def _version(value):
    if not isinstance(value, str) or len(value) > 256:
        _fail("WHEEL_IDENTITY")
    try:
        return Version(value)
    except InvalidVersion:
        _fail("WHEEL_IDENTITY")


def _tuple(value, *, limit=MAX_REQUIREMENTS):
    if type(value) is not tuple or len(value) > limit:
        _fail("WHEEL_DESCRIPTOR")
    return value


def _extras(values):
    values = _tuple(values, limit=MAX_EXTRAS)
    normalized = tuple(sorted(_name(value) for value in values))
    if len(normalized) != len(set(normalized)):
        _fail("WHEEL_EXTRA")
    return normalized


@dataclass(frozen=True)
class WheelTarget:
    python_full_version: str = "3.11.0"
    windows_release: str = "10"
    windows_version: str = "10.0.19041"

    def __post_init__(self):
        version = _version(self.python_full_version)
        if (len(version.release) != 3 or version.release[:2] not in ((3, 11), (3, 13))
                or version.is_prerelease or version.is_devrelease or version.local
                or version.epoch or str(version) != self.python_full_version
                or self.windows_release not in ("10", "11")
                or not isinstance(self.windows_version, str)
                or re.fullmatch(r"10\.0\.\d{1,10}", self.windows_version) is None):
            _fail("WHEEL_TARGET")

    @property
    def python_release(self):
        return Version(self.python_full_version).release[:2]

    def environment(self, extra=""):
        return {"implementation_name": "cpython", "implementation_version": self.python_full_version,
                "os_name": "nt", "platform_machine": "AMD64",
                "platform_python_implementation": "CPython", "platform_release": self.windows_release,
                "platform_system": "Windows", "platform_version": self.windows_version,
                "python_full_version": self.python_full_version,
                "python_version": ".".join(map(str, self.python_release)),
                "sys_platform": "win32", "extra": extra}


WINDOWS_CP311_X64 = WheelTarget()


@lru_cache(maxsize=2)
def windows_cpython_tags(release):
    interpreter = f"cp{release[0]}{release[1]}"
    platforms = ("win_amd64",)
    return frozenset((*cpython_tags(release, (interpreter,), platforms),
                      *compatible_tags(release, interpreter, platforms)))


@dataclass(frozen=True)
class WheelSpec:
    filename: str
    sha256: str
    size_bytes: int
    name: str
    version: str
    metadata_sha256: str
    wheel_metadata_sha256: str
    record_sha256: str


@dataclass(frozen=True)
class WheelFile:
    path: str
    size_bytes: int
    sha256: str


@dataclass(frozen=True)
class WheelRequirement:
    name: str
    extras: tuple[str, ...]
    specifier: str
    marker: str
    text: str


@dataclass(frozen=True)
class WheelMetadata:
    spec: WheelSpec
    name: str
    version: str
    requires_python: str
    requires_dist: tuple[str, ...]
    provided_extras: tuple[str, ...]
    tags: tuple[str, ...]
    files: tuple[WheelFile, ...]
    root_is_purelib: bool


def is_wheel_terms_path(path):
    """Recognize conventional terms/notice filenames within an admitted wheel."""
    return _TERMS_NAME.fullmatch(PurePosixPath(path).name) is not None


def admit_wheel_terms(metadata, expected):
    """Match catalog members against the wheel's exact RECORD-verified inventory."""
    if not expected:
        return
    members = {member.path: member for member in metadata.files if is_wheel_terms_path(member.path)}
    for member in expected:
        if not 0 < member.size_bytes <= MAX_WHEEL_TERMS_BYTES or members.get(member.path) != member:
            _fail("WHEEL_TERMS_CHANGED")


@dataclass(frozen=True)
class DistributionDescriptor:
    """Metadata-only fixture/catalog input; this does not prove installed bytes."""
    name: str
    version: str
    requires_python: str = ""
    requires_dist: tuple[str, ...] = ()
    dependencies: tuple[str, ...] = ()
    extras: tuple[str, ...] = ()
    provided_extras: tuple[str, ...] = ()
    tags: tuple[str, ...] = ()


@dataclass(frozen=True)
class ResolvedDistribution:
    name: str
    version: str
    extras: tuple[str, ...]
    dependencies: tuple[str, ...]
    source: str


def parse_wheel_requirement(raw):
    if (not isinstance(raw, str) or not raw.strip() or len(raw) > 4096
            or any(ord(char) < 32 or ord(char) == 127 for char in raw)):
        _fail("WHEEL_REQUIREMENT")
    try:
        requirement = Requirement(raw)
    except InvalidRequirement:
        _fail("WHEEL_REQUIREMENT")
    name = _name(requirement.name)
    if requirement.url is not None or requirement.name.casefold().endswith((".py", ".whl", ".zip", ".tar.gz")):
        _fail("WHEEL_REQUIREMENT")
    extras = _extras(tuple(requirement.extras))
    specifier, marker = str(requirement.specifier), str(requirement.marker or "")
    text = name + ("[" + ",".join(extras) + "]" if extras else "") + specifier
    if marker:
        text += "; " + marker
    return WheelRequirement(name, extras, specifier, marker, text)


def _requirements(values):
    parsed = tuple(parse_wheel_requirement(value) for value in _tuple(values))
    # Repeated Requires-Dist headers are valid metadata. Preserve their complete
    # canonical multiset; dependency closure separately deduplicates identities.
    return tuple(sorted(parsed, key=lambda item: item.text))


def _python_requirement(value, target):
    if not isinstance(value, str) or len(value) > 4096:
        _fail("WHEEL_PYTHON")
    try:
        parsed = SpecifierSet(value)
    except InvalidSpecifier:
        _fail("WHEEL_PYTHON")
    if not parsed.contains(target.python_full_version, prereleases=True):
        _fail("WHEEL_PYTHON")
    return str(parsed)


def validate_wheel_tags(tags, target=WINDOWS_CP311_X64):
    if not isinstance(target, WheelTarget):
        _fail("WHEEL_TARGET")
    values = _tuple(tags)
    if not values or any(not isinstance(tag, str) or len(tag) > 128
                         or re.fullmatch(r"[a-z0-9_]+-[a-z0-9_]+-[a-z0-9_]+", tag) is None
                         for tag in values):
        _fail("WHEEL_TAG")
    try:
        parsed = frozenset(tag for value in values for tag in parse_tag(value))
    except (ValueError, TypeError):
        _fail("WHEEL_TAG")
    if len(parsed) != len(values):
        _fail("WHEEL_TAG")
    if not parsed & windows_cpython_tags(target.python_release):
        _fail("WHEEL_TAG")
    return tuple(sorted(str(tag) for tag in parsed))


def _spec(spec, target):
    if (not isinstance(spec, WheelSpec) or not isinstance(spec.filename, str)
            or "/" in spec.filename or "\\" in spec.filename or len(spec.filename) > 512
            or type(spec.size_bytes) is not int or not 0 < spec.size_bytes <= MAX_WHEEL_BYTES
            or any(not isinstance(value, str) or _HEX.fullmatch(value) is None for value in (
                spec.sha256, spec.metadata_sha256, spec.wheel_metadata_sha256, spec.record_sha256))):
        _fail("WHEEL_SPEC")
    try:
        name, version, build, tags = parse_wheel_filename(spec.filename)
    except (ValueError, TypeError):
        _fail("WHEEL_SPEC")
    if _name(spec.name) != name or _version(spec.version) != version:
        _fail("WHEEL_IDENTITY")
    admitted_tags = validate_wheel_tags(tuple(sorted(str(tag) for tag in tags)), target)
    return str(name), str(version), build, admitted_tags


def _path(value):
    if (not isinstance(value, str) or not value or len(value) > 2048
            or value != unicodedata.normalize("NFC", value) or "\\" in value
            or len(value.encode("utf-8", "surrogatepass")) > 4096):
        _fail("WHEEL_PATH")
    parts = value.split("/")
    if len(parts) > 32:
        _fail("WHEEL_PATH")
    for part in parts:
        if (not part or part in (".", "..") or part.endswith((".", " "))
                or len(part.encode("utf-16-le", "surrogatepass")) > 510
                or _RESERVED.fullmatch(part.split(".")[0])
                or any(ord(char) < 32 or ord(char) == 127 or 0xD800 <= ord(char) <= 0xDFFF
                       or char in '<>:"|?*' for char in part)):
            _fail("WHEEL_PATH")
    return value


def _alias(value):
    return unicodedata.normalize("NFKC", value).casefold()


def _validate_data_payload(name, prefix, *, mode=0):
    """Allow inert data only; the installer repeats this pinned-byte policy."""
    parts = tuple(_alias(part) for part in _path(name).split("/"))
    if (any(part.endswith((".pth", "._pth", ".egg-link", ".dist-info", ".egg-info", ".data"))
            or part in ("pyvenv.cfg", "__pycache__") for part in parts)
            or any(part.split(".")[0] in ("sitecustomize", "usercustomize") for part in parts)):
        _fail("WHEEL_IMPORT_HOOK")
    if (any(parts[-1].endswith(suffix) for suffix in WHEEL_DATA_SUFFIXES)
            or re.search(r"\.(?:so|dll|dylib)\.", parts[-1])
            or mode & 0o111 or prefix.startswith(WHEEL_DATA_PREFIXES)):
        _fail("WHEEL_MEMBER")


def _central_directory(stream, size):
    """Bound central-directory allocation before ZipFile constructs its entries."""
    stream.seek(0)
    if stream.read(4) != b"PK\x03\x04":
        _fail("WHEEL_FORMAT")
    stream.seek(max(0, size - 65557))
    tail = stream.read(65557)
    index = tail.rfind(b"PK\x05\x06")
    if index < 0 or len(tail) - index < 22:
        _fail("WHEEL_FORMAT")
    _, disk, start_disk, disk_count, count, length, offset, comment = struct.unpack_from(
        "<4s4H2LH", tail, index)
    eod = size - len(tail) + index
    if disk or start_disk or disk_count != count or index + 22 + comment != len(tail):
        _fail("WHEEL_FORMAT")
    boundary = eod
    if count == 65535 or length == 0xFFFFFFFF or offset == 0xFFFFFFFF:
        if eod < 20:
            _fail("WHEEL_FORMAT")
        stream.seek(eod - 20)
        signature, zip_disk, zip_offset, disks = struct.unpack("<4sLQL", stream.read(20))
        if signature != b"PK\x06\x07" or zip_disk or disks != 1:
            _fail("WHEEL_FORMAT")
        stream.seek(zip_offset)
        record = stream.read(56)
        if len(record) != 56:
            _fail("WHEEL_FORMAT")
        signature, record_size, _, _, disk, start_disk, disk_count, count, length, offset = (
            struct.unpack("<4sQ2H2L4Q", record))
        if (signature != b"PK\x06\x06" or record_size != 44 or disk or start_disk
                or disk_count != count or zip_offset + 56 != eod - 20):
            _fail("WHEEL_FORMAT")
        boundary = zip_offset
    if (not 0 < count <= MAX_ENTRIES or not 0 < length <= MAX_CENTRAL_BYTES
            or offset < 4 or offset + length != boundary):
        _fail("WHEEL_LIMIT")
    stream.seek(offset)
    for _ in range(count):
        header = stream.read(46)
        if len(header) != 46 or header[:4] != b"PK\x01\x02":
            _fail("WHEEL_FORMAT")
        name_size, extra_size, comment_size = struct.unpack_from("<3H", header, 28)
        name = stream.read(name_size)
        if len(name) != name_size or b"\0" in name or b"\\" in name or extra_size > 4096:
            _fail("WHEEL_PATH")
        extra = stream.read(extra_size)
        position = 0
        while position < len(extra):
            if len(extra) - position < 4:
                _fail("WHEEL_MEMBER")
            identifier, extra_length = struct.unpack_from("<2H", extra, position)
            position += 4 + extra_length
            if position > len(extra) or identifier in (0x000D, 0x756E, 0x7075):
                _fail("WHEEL_MEMBER")
        stream.seek(comment_size, 1)
        if stream.tell() > offset + length:
            _fail("WHEEL_FORMAT")
    if stream.tell() != offset + length:
        _fail("WHEEL_FORMAT")
    return count, offset


def _members(source, count, central_offset):
    entries, nodes, explicit = [], {}, set()
    total = 0
    if len(source.infolist()) != count:
        _fail("WHEEL_FORMAT")
    for entry in source.infolist():
        directory = entry.is_dir()
        original = entry.orig_filename
        name = _path(original[:-1] if directory else original)
        if original != entry.filename:
            _fail("WHEEL_PATH")
        mode = (entry.external_attr >> 16) & 0xF000
        if (entry.flag_bits & 1 or entry.external_attr & (0x400 | 0x40)
                or mode not in (0, stat.S_IFREG, stat.S_IFDIR)
                or mode != 0 and (mode == stat.S_IFDIR) != directory
                or entry.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)
                or not 0 <= entry.file_size <= MAX_MEMBER_BYTES
                or directory and entry.file_size
                or entry.header_offset < 0 or entry.header_offset >= central_offset
                or entry.file_size > max(CHUNK_BYTES, entry.compress_size * 1000)):
            _fail("WHEEL_MEMBER")
        total += entry.file_size
        if total > MAX_INFLATED_BYTES:
            _fail("WHEEL_LIMIT")
        key = _alias(name)
        if key in explicit:
            _fail("WHEEL_ALIAS")
        explicit.add(key)
        parts = name.split("/")
        for index in range(1, len(parts) + 1):
            node = "/".join(parts[:index])
            is_directory = index < len(parts) or directory
            previous = nodes.get(_alias(node))
            if previous is not None and previous != (node, is_directory):
                _fail("WHEEL_ALIAS")
            nodes[_alias(node)] = (node, is_directory)
            if len(nodes) > MAX_ENTRIES:
                _fail("WHEEL_LIMIT")
        entries.append((name, directory, entry))
    files = {name for name, directory, _ in entries if not directory}
    parents = {"/".join(parts[:index]) for file in files for parts in (file.split("/"),)
               for index in range(1, len(parts))}
    if any(directory and name not in parents for name, directory, _ in entries):
        _fail("WHEEL_MEMBER")
    return tuple(entries)


def _message(raw):
    if b"\0" in raw or b"\r" in raw.replace(b"\r\n", b""):
        _fail("WHEEL_METADATA")
    try:
        raw.decode("utf-8", "strict")
        result = BytesParser(policy=policy.default.clone(raise_on_defect=True)).parsebytes(raw)
    except (ValueError, UnicodeError, errors.MessageError, errors.MessageDefect):
        _fail("WHEEL_METADATA")
    return result


def _header(message, name, *, required=True):
    values = message.get_all(name, [])
    if len(values) > 1 or required and len(values) != 1:
        _fail("WHEEL_METADATA")
    value = str(values[0]).strip() if values else ""
    if len(value) > 4096 or any(ord(char) < 32 or ord(char) == 127 for char in value):
        _fail("WHEEL_METADATA")
    return value


def _import_fields(message, metadata_version):
    """Validate Metadata 2.5 declarations without importing their named modules."""
    values = (message.get_all("Import-Name", []), message.get_all("Import-Namespace", []))
    if (sum(map(len, values)) > MAX_IMPORT_FIELDS
            or any(values) and metadata_version != "2.5"):
        _fail("WHEEL_METADATA")
    names = (set(), set())
    for index, headers in enumerate(values):
        for header in headers:
            value = str(header).strip()
            if len(value) > 4096 or any(ord(char) < 32 and char != "\t" or ord(char) == 127 for char in value):
                _fail("WHEEL_METADATA")
            parts = value.split(";")
            name = parts[0].strip()
            if (len(parts) > 2 or len(parts) == 2 and (not name or parts[1].strip() != "private")
                    or not name and index == 1
                    or name and any(not part.isidentifier() or keyword.iskeyword(part) for part in name.split("."))):
                _fail("WHEEL_METADATA")
            names[index].add(name)
    if names[0] & names[1] or "" in names[0] and (names[0] != {""} or names[1]):
        _fail("WHEEL_METADATA")
    # An explicit empty Import-Name declares no modules, unlike an omitted field.
    return "" in names[0]


def _wheel_metadata(metadata, wheel, expected_name, expected_version, expected_build, tags, target, files=None):
    message, wheel_message = _message(metadata), _message(wheel)
    metadata_version = _header(message, "Metadata-Version")
    dynamic = message.get_all("Dynamic", [])
    if (metadata_version not in ("1.2", "2.1", "2.2", "2.3", "2.4", "2.5")
            or len(dynamic) > MAX_DYNAMIC_FIELDS
            or dynamic and metadata_version in ("1.2", "2.1")
            or _name(_header(message, "Name")) != expected_name
            or _version(_header(message, "Version")) != _version(expected_version)):
        _fail("WHEEL_METADATA")
    for value in dynamic:
        field = str(value).strip()
        if (re.fullmatch(r"[A-Za-z][A-Za-z0-9-]{0,63}", field) is None
                or field.casefold() not in _DYNAMIC_FIELDS
                or metadata_version in ("2.2", "2.3")
                    and field.casefold() in ("license-expression", "license-file")
                or metadata_version != "2.5" and field.casefold() in ("import-name", "import-namespace")):
            _fail("WHEEL_METADATA")
    # Wheel Dynamic headers are informational. Validate the actual pinned wheel
    # values below, never substitute values from source-distribution metadata.
    no_imports = _import_fields(message, metadata_version)
    if no_imports and files is not None and any(
            not name.split("/")[0].endswith(".dist-info")
            and _alias(name).endswith((".py", ".pyw", ".pyc", ".pyo", ".pyd")) for name in files):
        _fail("WHEEL_METADATA")
    requires_python = _python_requirement(_header(message, "Requires-Python", required=False), target)
    requires_dist = tuple(item.text for item in _requirements(tuple(
        str(value).strip() for value in message.get_all("Requires-Dist", []))))
    provided_extras = _extras(tuple(str(value).strip() for value in message.get_all("Provides-Extra", [])))
    if _header(wheel_message, "Wheel-Version") != "1.0":
        _fail("WHEEL_METADATA")
    pure = _header(wheel_message, "Root-Is-Purelib")
    if pure not in ("true", "false"):
        _fail("WHEEL_METADATA")
    build = _header(wheel_message, "Build", required=False)
    expected = str(expected_build[0]) + expected_build[1] if expected_build else ""
    if build != expected:
        _fail("WHEEL_METADATA")
    actual_tags = validate_wheel_tags(tuple(str(value).strip() for value in wheel_message.get_all("Tag", [])), target)
    if actual_tags != tags:
        _fail("WHEEL_TAG")
    return requires_python, requires_dist, provided_extras, pure == "true"


def _record(raw, files, record_name):
    if len(raw) > MAX_RECORD_BYTES or b"\0" in raw:
        _fail("WHEEL_RECORD")
    rows = {}
    try:
        reader = csv.reader(io.StringIO(raw.decode("utf-8", "strict"), newline=""), strict=True)
        for row in reader:
            if len(row) != 3 or len(rows) >= MAX_ENTRIES:
                _fail("WHEEL_RECORD")
            name = _path(row[0])
            if _alias(name) in rows:
                _fail("WHEEL_RECORD")
            if name == record_name:
                if row[1:] != ["", ""]:
                    _fail("WHEEL_RECORD")
            else:
                if (re.fullmatch(r"sha256=[A-Za-z0-9_-]{43}", row[1]) is None
                        or re.fullmatch(r"0|[1-9][0-9]{0,12}", row[2]) is None):
                    _fail("WHEEL_RECORD")
                expected = files.get(name)
                if expected is None:
                    _fail("WHEEL_RECORD")
                encoded = base64.urlsafe_b64encode(bytes.fromhex(expected.sha256)).decode().rstrip("=")
                if row[1] != "sha256=" + encoded or int(row[2]) != expected.size_bytes:
                    _fail("WHEEL_RECORD")
            rows[_alias(name)] = name
    except (UnicodeError, csv.Error, ValueError):
        _fail("WHEEL_RECORD")
    if set(rows.values()) != set(files):
        _fail("WHEEL_RECORD")


def admit_wheel(path, spec, *, descriptor=None, target=WINDOWS_CP311_X64, cancel=None):
    """Prove pinned wheel/metadata/RECORD bytes without writing or importing them."""
    name, version, build, tags = _spec(spec, target)
    try:
        path = Path(path)
        safe = path.is_absolute() and ".." not in path.parts and path.resolve() == path
    except (OSError, TypeError, ValueError):
        safe = False
    if not safe:
        _fail("WHEEL_PATH")
    _guard(cancel)
    owner = None
    try:
        owner = _open_wheel(path)
        stream = owner
        if owner.size != spec.size_bytes:
            _fail("WHEEL_HASH_CHANGED")
        digest, size = hashlib.sha256(), 0
        while chunk := stream.read(CHUNK_BYTES):
            _guard(cancel)
            size += len(chunk)
            if size > spec.size_bytes:
                _fail("WHEEL_HASH_CHANGED")
            digest.update(chunk)
        if size != spec.size_bytes or digest.hexdigest() != spec.sha256:
            _fail("WHEEL_HASH_CHANGED")
        count, offset = _central_directory(stream, size)
        with zipfile.ZipFile(stream) as source:
            members = _members(source, count, offset)
            roots = {part for member, _, _ in members for part in member.split("/")
                     if part.casefold().endswith(".dist-info")}
            if len(roots) != 1:
                _fail("WHEEL_METADATA")
            root = roots.pop()
            if not root.endswith(".dist-info"):
                _fail("WHEEL_METADATA")
            stem = root[:-len(".dist-info")]
            if "-" not in stem:
                _fail("WHEEL_METADATA")
            info_name, info_version = stem.rsplit("-", 1)
            if _name(info_name) != name or _version(info_version) != _version(version):
                _fail("WHEEL_METADATA")
            metadata_names = {root + "/METADATA": (MAX_METADATA_BYTES, spec.metadata_sha256),
                              root + "/WHEEL": (64 * 1024, spec.wheel_metadata_sha256),
                              root + "/RECORD": (MAX_RECORD_BYTES, spec.record_sha256)}
            files, buffers = {}, {}
            for member_name, directory, entry in members:
                _guard(cancel)
                if directory:
                    continue
                parts = member_name.split("/")
                if (any(part.endswith(".dist-info") for part in parts[1:])
                        or parts[0].casefold().endswith(".data") and (parts[0] != stem + ".data"
                            or len(parts) < 3 or parts[1] not in ("purelib", "platlib", "data"))
                        or member_name in (root + "/direct_url.json", root + "/RECORD.jws",
                                           root + "/RECORD.p7s")):
                    _fail("WHEEL_MEMBER")
                maximum = metadata_names.get(member_name, (MAX_MEMBER_BYTES, ""))[0]
                if entry.file_size > maximum:
                    _fail("WHEEL_LIMIT")
                member_hash, member_size = hashlib.sha256(), 0
                buffer = bytearray() if member_name in metadata_names else None
                data_name = "/".join(parts[2:]) if parts[0] == stem + ".data" and parts[1] == "data" else ""
                prefix = bytearray()
                with source.open(entry) as member:
                    while chunk := member.read(CHUNK_BYTES):
                        _guard(cancel)
                        member_size += len(chunk)
                        if member_size > entry.file_size or member_size > maximum:
                            _fail("WHEEL_LIMIT")
                        member_hash.update(chunk)
                        if buffer is not None:
                            buffer.extend(chunk)
                        if data_name and len(prefix) < WHEEL_DATA_PREFIX_BYTES:
                            prefix.extend(chunk[:WHEEL_DATA_PREFIX_BYTES - len(prefix)])
                if member_size != entry.file_size:
                    _fail("WHEEL_MEMBER")
                if data_name:
                    _validate_data_payload(data_name, bytes(prefix), mode=entry.external_attr >> 16)
                files[member_name] = WheelFile(member_name, member_size, member_hash.hexdigest())
                if buffer is not None:
                    if member_hash.hexdigest() != metadata_names[member_name][1]:
                        _fail("WHEEL_METADATA_CHANGED")
                    buffers[member_name] = bytes(buffer)
            if set(buffers) != set(metadata_names):
                _fail("WHEEL_METADATA")
            record_name = root + "/RECORD"
            _record(buffers[record_name], files, record_name)
            requires_python, requires_dist, extras, pure = _wheel_metadata(
                buffers[root + "/METADATA"], buffers[root + "/WHEEL"], name, version, build, tags, target, files)
            result = WheelMetadata(spec, name, version, requires_python, requires_dist, extras, tags,
                                   tuple(files[key] for key in sorted(files)), pure)
            if descriptor is not None:
                _match_descriptor(result, descriptor, target)
            owner.assert_identity()
            _guard(cancel)
            return result
    except WheelValidationError:
        raise
    except (OSError, ValueError, RuntimeError, zipfile.BadZipFile, struct.error, EOFError):
        _fail("WHEEL_FORMAT")
    finally:
        if owner is not None and not owner.retry_cleanup():
            raise WheelValidationError("WHEEL_READ_CLEANUP", retained_owners=(owner,)) from None


def _match_descriptor(metadata, descriptor, target):
    try:
        if (_name(descriptor.name) != metadata.name or _version(descriptor.version) != _version(metadata.version)
                or _python_requirement(descriptor.requires_python, target) != metadata.requires_python
                or tuple(item.text for item in _requirements(descriptor.requires_dist)) != metadata.requires_dist
                or _extras(descriptor.provided_extras) != metadata.provided_extras
                or validate_wheel_tags(descriptor.tags, target) != metadata.tags
                or not set(_extras(descriptor.extras)) <= set(metadata.provided_extras)):
            _fail("WHEEL_DESCRIPTOR_CHANGED")
    except AttributeError:
        _fail("WHEEL_DESCRIPTOR")


def _active(requirement, extras, target):
    if not requirement.marker:
        return True
    if packaging.__version__ != PACKAGING_MARKER_VERSION:
        _fail("WHEEL_PACKAGING_VERSION")
    try:
        marker = Requirement(requirement.text).marker
        # Public Marker.evaluate queries the host before applying explicit values.
        # Packaging 26.3 is pinned: its private parsed evaluator preserves PEP 508
        # comparisons/extra normalization without host queries or a global patch.
        # WheelTarget already supplies canonical full Python versions, all standard
        # metadata environment fields and the normalized active extra context.
        return any(markers._evaluate_markers(marker._markers, target.environment(extra))
                   for extra in ("", *sorted(extras)))
    except (ValueError, KeyError):
        _fail("WHEEL_REQUIREMENT")


def validate_descriptor_closure(wheels, bundled, roots, target=WINDOWS_CP311_X64):
    """Validate exact finite catalog edges/extras; no dynamic version resolution."""
    if not isinstance(target, WheelTarget):
        _fail("WHEEL_TARGET")
    wheels, bundled, roots = _tuple(wheels, limit=MAX_DISTRIBUTIONS), _tuple(
        bundled, limit=MAX_DISTRIBUTIONS), _tuple(roots, limit=MAX_DISTRIBUTIONS)
    if not roots or len(wheels) + len(bundled) > MAX_DISTRIBUTIONS:
        _fail("WHEEL_DEPENDENCY_CLOSURE")
    catalogue, total_requirements = {}, 0
    try:
        for source, descriptors in (("wheel", wheels), ("bundled", bundled)):
            for descriptor in descriptors:
                name, version = _name(descriptor.name), _version(descriptor.version)
                if name in catalogue:
                    _fail("WHEEL_DEPENDENCY_CLOSURE")
                _python_requirement(descriptor.requires_python, target)
                requirements = _requirements(descriptor.requires_dist)
                total_requirements += len(requirements)
                if total_requirements > MAX_TOTAL_REQUIREMENTS:
                    _fail("WHEEL_LIMIT")
                declared = tuple(sorted(_name(value) for value in _tuple(descriptor.dependencies)))
                if len(declared) != len(set(declared)):
                    _fail("WHEEL_DEPENDENCY_CLOSURE")
                requested, provided = _extras(descriptor.extras), _extras(descriptor.provided_extras)
                if not set(requested) <= set(provided):
                    _fail("WHEEL_EXTRA")
                if source == "wheel":
                    validate_wheel_tags(descriptor.tags, target)
                catalogue[name] = (version, requirements, declared, requested, provided, source)
    except AttributeError:
        _fail("WHEEL_DESCRIPTOR")
    activated, edges, pending, queued = {}, {}, [], set()

    def admit(requirement):
        entry = catalogue.get(requirement.name)
        if entry is None or not SpecifierSet(requirement.specifier).contains(entry[0], prereleases=True):
            _fail("WHEEL_DEPENDENCY_CLOSURE")
        extras = set(requirement.extras)
        if not extras <= set(entry[4]):
            _fail("WHEEL_EXTRA")
        if requirement.name not in activated:
            activated[requirement.name] = extras
            pending.append(requirement.name)
            queued.add(requirement.name)
        elif not extras <= activated[requirement.name]:
            activated[requirement.name].update(extras)
            if requirement.name not in queued:
                pending.append(requirement.name)
                queued.add(requirement.name)

    root_names = set()
    for raw in roots:
        requirement = parse_wheel_requirement(raw)
        if requirement.name in root_names or not _active(requirement, (), target):
            _fail("WHEEL_DEPENDENCY_CLOSURE")
        root_names.add(requirement.name)
        admit(requirement)
    while pending:
        name = pending.pop()
        queued.remove(name)
        entry = catalogue[name]
        active_edges = set()
        for requirement in entry[1]:
            if _active(requirement, activated[name], target):
                active_edges.add(requirement.name)
                admit(requirement)
        edges[name] = active_edges
    if set(activated) != set(catalogue):
        _fail("WHEEL_UNEXPECTED_DISTRIBUTION")
    result = []
    for name in sorted(catalogue):
        version, _, declared, requested, _, source = catalogue[name]
        if tuple(sorted(activated[name])) != requested:
            _fail("WHEEL_EXTRA")
        if tuple(sorted(edges[name])) != declared:
            _fail("WHEEL_DEPENDENCY_CLOSURE")
        result.append(ResolvedDistribution(name, str(version), requested, declared, source))
    return tuple(result)
