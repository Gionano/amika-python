"""Static, pinned admission for an explicitly reviewed Cubism Native Core DLL.

This module never loads a library or grants license/distribution approval. Its
caller must keep the context open until every Core object has been disposed.
"""

from contextlib import contextmanager
import hashlib
import os
from pathlib import Path
import re
import stat
import struct

from .capabilities import (ArtifactInspectionError, MAX_NATIVE_BYTES, MAX_PE_NAMES,
                           inspect_native_artifact)
from .model import ModelValidationError
from .physics import _pin_cache
from .snapshot import _read_pin


_SHA256 = re.compile(r"[0-9a-f]{64}\Z")
_SYMBOL = re.compile(r"[A-Za-z][A-Za-z0-9_]{0,127}\Z")
_SYSTEM_IMPORTS = frozenset({"kernel32.dll", "ntdll.dll", "ucrtbase.dll", "msvcrt.dll",
                            "vcruntime140.dll", "vcruntime140_1.dll", "msvcp140.dll"})
_CRT_APISETS = frozenset(f"api-ms-win-crt-{category}-l1-1-0.dll" for category in (
    "conio", "convert", "environment", "filesystem", "heap", "locale", "math",
    "multibyte", "private", "process", "runtime", "stdio", "string", "time", "utility"))
_CODES = frozenset({"invalid_request", "unsafe_core_path", "core_unavailable",
                    "core_changed", "core_hash_mismatch", "unsupported_core_artifact",
                    "invalid_core_artifact", "missing_core_exports",
                    "unsupported_core_dependency", "forwarded_core_export"})


class NativeCoreAdmissionError(ValueError):
    """A bounded code without selected paths or native diagnostics."""

    def __init__(self, code):
        self.code = code if code in _CODES else "invalid_core_artifact"
        super().__init__(self.code)


def _local_root():
    """Keep this optional diagnostic in the source/frozen repository layout."""
    from .crash_fixture import FixtureError, _repository
    try:
        return _repository() / ".local"
    except (FixtureError, OSError, ValueError, RuntimeError):
        raise NativeCoreAdmissionError("unsafe_core_path") from None


def _selection(path, expected_sha256, required_exports):
    try:
        path_bytes = str(path).encode("utf-8") if isinstance(path, (str, Path)) else b""
    except UnicodeError:
        raise NativeCoreAdmissionError("invalid_request") from None
    if (not isinstance(path, (str, Path)) or not path_bytes or "\0" in str(path)
            or len(path_bytes) > 32768
            or not isinstance(expected_sha256, str) or not _SHA256.fullmatch(expected_sha256)
            or type(required_exports) is not tuple or not 1 <= len(required_exports) <= MAX_PE_NAMES
            or any(not isinstance(name, str) or not _SYMBOL.fullmatch(name)
                   for name in required_exports)
            or len(set(required_exports)) != len(required_exports)):
        raise NativeCoreAdmissionError("invalid_request")
    selected = Path(path)
    if (not selected.is_absolute() or ".." in selected.parts
            or selected.suffix.casefold() != ".dll"
            or not selected.is_relative_to(_local_root())):
        raise NativeCoreAdmissionError("unsafe_core_path")
    try:
        if selected.resolve(strict=True) != selected:
            raise NativeCoreAdmissionError("unsafe_core_path")
    except OSError:
        raise NativeCoreAdmissionError("core_unavailable") from None
    return selected


def _identity(info):
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _code_exports(data, required_exports):
    """Bound public PE tables; require direct executable entrypoints only.

    Forwarders can ask the loader for another DLL even when imports look safe.
    Delay imports are rejected rather than trusting a later dependency lookup.
    """
    def unpack(fmt, offset):
        size = struct.calcsize(fmt)
        if type(offset) is not int or not 0 <= offset <= len(data) - size:
            raise NativeCoreAdmissionError("invalid_core_artifact")
        return struct.unpack_from(fmt, data, offset)

    pe, = unpack("<I", 0x3C)
    optional = pe + 24
    section_count, = unpack("<H", pe + 6)
    optional_size, characteristics = unpack("<HH", pe + 20)
    if not characteristics & 0x2000:  # IMAGE_FILE_DLL
        raise NativeCoreAdmissionError("unsupported_core_artifact")
    headers, = unpack("<I", optional + 60)
    directory_count, = unpack("<I", optional + 108)
    if directory_count > 13:
        delay_rva, delay_size = unpack("<II", optional + 112 + 13 * 8)
        if delay_rva or delay_size:
            raise NativeCoreAdmissionError("unsupported_core_dependency")
    sections = []
    for index in range(section_count):
        entry = optional + optional_size + index * 40
        virtual_size, rva, raw_size, raw = unpack("<IIII", entry + 8)
        flags, = unpack("<I", entry + 36)
        if raw > len(data) or raw_size > len(data) - raw:
            raise NativeCoreAdmissionError("invalid_core_artifact")
        if raw_size and (raw < headers or rva < headers):
            raise NativeCoreAdmissionError("invalid_core_artifact")
        virtual_span = max(virtual_size, raw_size)
        if rva + virtual_span > 0x100000000:
            raise NativeCoreAdmissionError("invalid_core_artifact")
        for other_rva, other_span, other_raw_size, other_raw, _ in sections:
            if (virtual_span and other_span and rva < other_rva + other_span
                    and other_rva < rva + virtual_span):
                raise NativeCoreAdmissionError("invalid_core_artifact")
            if (raw_size and other_raw_size and raw < other_raw + other_raw_size
                    and other_raw < raw + raw_size):
                raise NativeCoreAdmissionError("invalid_core_artifact")
        sections.append((rva, virtual_span, raw_size, raw, flags))

    def offset(rva, size, *, executable=False):
        if type(rva) is not int or size < 0 or rva + size > 0x100000000:
            raise NativeCoreAdmissionError("invalid_core_artifact")
        if not executable and 0 <= rva < headers and rva + size <= min(headers, len(data)):
            return rva
        for start, _, length, raw, flags in sections:
            if start <= rva and rva - start + size <= length:
                if executable and not flags & 0x20000000:  # IMAGE_SCN_MEM_EXECUTE
                    raise NativeCoreAdmissionError("invalid_core_artifact")
                return raw + rva - start
        raise NativeCoreAdmissionError("invalid_core_artifact")

    export_rva, export_size = unpack("<II", optional + 112)
    if not export_rva or export_size < 40 or export_rva + export_size > 0x100000000:
        raise NativeCoreAdmissionError("missing_core_exports")
    table = offset(export_rva, 40)
    function_count, name_count, functions_rva, names_rva, ordinals_rva = unpack("<IIIII", table + 20)
    if not (1 <= function_count <= MAX_PE_NAMES and 1 <= name_count <= MAX_PE_NAMES):
        raise NativeCoreAdmissionError("invalid_core_artifact")
    functions = offset(functions_rva, function_count * 4)
    names = offset(names_rva, name_count * 4)
    ordinals = offset(ordinals_rva, name_count * 2)
    wanted, observed, seen_names = set(required_exports), set(), set()
    for index in range(name_count):
        name_rva, = unpack("<I", names + index * 4)
        start = offset(name_rva, 1)
        stop = data.find(b"\0", start, min(len(data), start + 129))
        if stop < 0:
            raise NativeCoreAdmissionError("invalid_core_artifact")
        offset(name_rva, stop - start + 1)
        try:
            name = data[start:stop].decode("ascii")
        except UnicodeError:
            raise NativeCoreAdmissionError("invalid_core_artifact") from None
        if name in seen_names:
            raise NativeCoreAdmissionError("invalid_core_artifact")
        seen_names.add(name)
        ordinal, = unpack("<H", ordinals + index * 2)
        if ordinal >= function_count:
            raise NativeCoreAdmissionError("invalid_core_artifact")
        if name not in wanted:
            continue
        address, = unpack("<I", functions + ordinal * 4)
        if export_rva <= address < export_rva + export_size:
            raise NativeCoreAdmissionError("forwarded_core_export")
        offset(address, 1, executable=True)
        observed.add(name)
    if observed != wanted:
        raise NativeCoreAdmissionError("missing_core_exports")


@contextmanager
def pin_admitted_core(path, expected_sha256, required_exports):
    """Yield inspected metadata while keeping reviewed DLL bytes/ancestry pinned.

    Call from the isolated Core worker. Admission proves file identity and a
    bounded static dependency profile; it does not prove ABI or model behavior.
    """
    selected = _selection(path, expected_sha256, required_exports)
    yielded = False
    try:
        with _pin_cache(selected.parent), _read_pin(selected, snapshot_file=True) as stream:
            if selected.resolve(strict=True) != selected:
                raise NativeCoreAdmissionError("unsafe_core_path")
            before = os.fstat(stream.fileno())
            if (not stat.S_ISREG(before.st_mode) or before.st_nlink != 1
                    or not 128 <= before.st_size <= MAX_NATIVE_BYTES):
                raise NativeCoreAdmissionError("invalid_core_artifact")
            data = stream.read(before.st_size + 1)
            if (len(data) != before.st_size
                    or _identity(before) != _identity(os.fstat(stream.fileno()))):
                raise NativeCoreAdmissionError("core_changed")
            if hashlib.sha256(data).hexdigest() != expected_sha256:
                raise NativeCoreAdmissionError("core_hash_mismatch")
            artifact = inspect_native_artifact(selected)
            if artifact.sha256 != expected_sha256 or artifact.size != len(data):
                raise NativeCoreAdmissionError("core_changed")
            if artifact.machine != 0x8664:
                raise NativeCoreAdmissionError("unsupported_core_artifact")
            _code_exports(data, required_exports)
            if not set(required_exports).issubset(artifact.exports):
                raise NativeCoreAdmissionError("missing_core_exports")
            if any(name.casefold() not in _SYSTEM_IMPORTS and name.casefold() not in _CRT_APISETS
                   for name in artifact.imports):
                raise NativeCoreAdmissionError("unsupported_core_dependency")
            yielded = True
            yield artifact
    except NativeCoreAdmissionError:
        raise
    except ArtifactInspectionError:
        if yielded:
            raise
        raise NativeCoreAdmissionError("invalid_core_artifact") from None
    except ModelValidationError:
        if yielded:
            raise
        raise NativeCoreAdmissionError("unsafe_core_path") from None
    except (OSError, ValueError):
        if yielded:
            raise
        raise NativeCoreAdmissionError("core_unavailable") from None
