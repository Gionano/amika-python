"""Standalone offline embedded-environment byte and controlled-import verifier.

Launch only with an independently pinned environment and an owned process:
``python.exe -I -S -B engine_verify.py --request PATH --request-sha256 SHA256``.
The parent retains its complete environment lease through child/Job termination
and stream/handle cleanup. ``cleanup_confirmed`` covers this child's pins only.
This result alone is neither a runtime receipt nor proof of global quiescence.
No Amika imports, package installation, model loading, or import-time execution.
"""

from __future__ import annotations

import argparse
import base64
from contextlib import contextmanager, redirect_stdout
import csv
import ctypes
from ctypes import wintypes
from email import policy
from email.parser import BytesParser
import hashlib
import importlib
import importlib.util
import io
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat
import struct
import sys
import unicodedata
import zipfile


MAX_REQUEST_BYTES = 16 * 1024**2
MAX_FILES = 50_000
MAX_DIRECTORIES = 50_000
MAX_FILE_BYTES = 8 * 1024**3
MAX_TREE_BYTES = 64 * 1024**3
MAX_METADATA_BYTES = 2 * 1024**2
MAX_RECORD_BYTES = 32 * 1024**2
MAX_DISTRIBUTIONS = 1024
MAX_IMPORTS = 64
MAX_SOURCE_BYTES = 128 * 1024**2
MAX_SOURCE_MEMBERS = 4096
MAX_SOURCE_MEMBER_BYTES = 64 * 1024**2
MAX_SOURCE_INFLATED_BYTES = 256 * 1024**2
MAX_SOURCE_CENTRAL_BYTES = 4 * 1024**2
CHUNK_BYTES = 1024**2
PATH_CONFIG = b"python311.zip\n.\n../site\n"
WHEEL_DATA_SUFFIXES = frozenset((
    ".py", ".pyw", ".pyi", ".pyc", ".pyo", ".pyd", ".exe", ".com", ".dll", ".so", ".dylib",
    ".bat", ".cmd", ".ps1", ".vbs", ".vbe", ".js", ".jse", ".wsf", ".wsh", ".sh",
    ".bash", ".scr", ".cpl", ".msi", ".msp", ".jar", ".class", ".zip", ".whl", ".egg",
))
WHEEL_DATA_PREFIXES = tuple(bytes.fromhex(value) for value in (
    "4d5a", "7f454c46", "feedface", "cefaedfe", "feedfacf", "cffaedfe", "cafebabe", "bebafeca",
    "cafebabf", "bfbafeca", "504b0304", "504b0506", "504b0708", "a70d0d0a", "2321",
))
_HEX = re.compile(r"[a-f0-9]{64}\Z")
_VERSION = re.compile(r"3\.11\.(?:0|[1-9][0-9]{0,2})\Z")
_NAME = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*\Z")
_IMPORT = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,63}\Z")
_RESERVED = re.compile(r"(?:con|prn|aux|nul|com[1-9¹²³]|lpt[1-9¹²³])(?:\..*)?\Z", re.I)
_RETAINED = {}
_CACHE_ENV = {
    "HF_HOME": "hub-state", "HF_HUB_CACHE": "hub", "HF_ASSETS_CACHE": "assets",
    "TRANSFORMERS_CACHE": "transformers", "HF_TOKEN_PATH": "token", "TORCH_HOME": "torch",
    "TORCH_EXTENSIONS_DIR": "extensions", "TORCHINDUCTOR_CACHE_DIR": "inductor",
    "CUDA_CACHE_PATH": "cuda", "XDG_CACHE_HOME": "xdg",
    "HUGGINGFACE_HUB_CACHE": "hub", "HF_MODULES_CACHE": "modules", "MPLCONFIGDIR": "matplotlib",
    "NUMBA_CACHE_DIR": "numba", "PYTORCH_KERNEL_CACHE_PATH": "kernels",
    "USERPROFILE": "user", "HOME": "user", "APPDATA": "roaming", "LOCALAPPDATA": "local",
}
_PYTHON_ENV = {"PYTHONHOME", "PYTHONPATH", "PYTHONUSERBASE", "PYTHONSTARTUP", "PYTHONINSPECT",
               "PYTHONPYCACHEPREFIX", "_PYTHON_HOST_PLATFORM"}


class VerificationError(ValueError):
    """Only bounded codes cross this standalone process boundary."""

    def __init__(self, code, *, retained_owners=()):
        self.code, self.retained_owners = code, tuple(retained_owners)
        super().__init__(code)


def canonical_bytes(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=True, allow_nan=False).encode("ascii")


def _fail(code):
    raise VerificationError(code)


def _pairs(items):
    result = {}
    for key, value in items:
        if key in result:
            _fail("INVALID_REQUEST_JSON")
        result[key] = value
    return result


def _json(raw):
    try:
        return json.loads(raw.decode("utf-8"), object_pairs_hook=_pairs,
                          parse_constant=lambda _: _fail("INVALID_REQUEST_JSON"))
    except (ValueError, UnicodeError, RecursionError):
        _fail("INVALID_REQUEST_JSON")


def _keys(value, expected):
    if not isinstance(value, dict) or set(value) != set(expected):
        _fail("INVALID_REQUEST_SCHEMA")


def _digest(value):
    if not isinstance(value, str) or not _HEX.fullmatch(value):
        _fail("INVALID_REQUEST_DIGEST")


def _absolute(value):
    if not isinstance(value, str) or not 1 <= len(value) <= 4096:
        _fail("UNSAFE_PATH")
    path = Path(value)
    if (not path.is_absolute() or ".." in path.parts or path == Path(path.anchor)
            or str(path).startswith(("\\\\", "//"))
            or any(part.endswith((" ", ".")) or _RESERVED.fullmatch(part)
                   or any(ord(char) < 32 for char in part) for part in path.parts[1:])):
        _fail("UNSAFE_PATH")
    return path


def _relative(value, *, directory=False):
    if (not isinstance(value, str) or not 1 <= len(value) <= 1024 or "\\" in value
            or ":" in value or any(ord(char) < 32 or ord(char) == 127 for char in value)):
        _fail("UNSAFE_TREE_PATH")
    parts = value.split("/")
    if (parts[0] not in ("runtime", "site") or len(parts) > 64
            or not directory and len(parts) < 2
            or any(not part or part in (".", "..") or len(part) > 255
                   or part.endswith((" ", ".")) or _RESERVED.fullmatch(part) for part in parts)):
        _fail("UNSAFE_TREE_PATH")
    return value


def _path(request, relative):
    root, *parts = relative.split("/")
    return Path(request[root + "_root"]).joinpath(*parts)


def _forbidden(relative):
    parts = relative.lower().split("/")
    name = parts[-1]
    return (name.endswith((".pth", ".pyc", ".pyo")) or "__pycache__" in parts
            or name.split(".", 1)[0] in ("sitecustomize", "usercustomize")
            or name.endswith("._pth") and relative != "runtime/python311._pth")


def _validate_data_payload(relative, prefix=b"", *, mode=0):
    """Independent literal copy of the source wheel's inert-data policy."""
    _relative(relative)
    if not relative.startswith("runtime/") or relative != unicodedata.normalize("NFC", relative):
        _fail("INVALID_RUNTIME_DATA")
    original = relative.split("/")
    if (len(original) > 33 or any(len(part.encode("utf-16-le", "surrogatepass")) > 510
            or any(0xD800 <= ord(char) <= 0xDFFF or char in '<>:"|?*' for char in part) for part in original)):
        _fail("INVALID_RUNTIME_DATA")
    parts = tuple(unicodedata.normalize("NFKC", part).casefold() for part in original)
    if (any(part.endswith((".pth", "._pth", ".egg-link", ".dist-info", ".egg-info", ".data"))
            or part in ("pyvenv.cfg", "__pycache__") for part in parts)
            or any(part.split(".")[0] in ("sitecustomize", "usercustomize") for part in parts)):
        _fail("RUNTIME_DATA_IMPORT_HOOK")
    if (any(parts[-1].endswith(suffix) for suffix in WHEEL_DATA_SUFFIXES)
            or re.search(r"\.(?:so|dll|dylib)\.", parts[-1])
            or mode & 0o111 or prefix.startswith(WHEEL_DATA_PREFIXES)):
        _fail("RUNTIME_DATA_EXECUTABLE")


def validate_request(request):
    """Validate only the strict data schema, with no disk or import side effects."""
    _keys(request, {"schema_version", "contract_digest", "recipe_digest", "tree_digest",
                    "runtime_root", "site_root", "cache_root", "temp_root", "recipe", "tree"})
    if type(request["schema_version"]) is not int or request["schema_version"] not in (1, 2):
        _fail("INVALID_REQUEST_SCHEMA")
    schema = request["schema_version"]
    for key in ("contract_digest", "recipe_digest", "tree_digest"):
        _digest(request[key])
    paths = {key: _absolute(request[key]) for key in ("runtime_root", "site_root", "cache_root", "temp_root")}
    if (paths["runtime_root"].name != "runtime" or paths["site_root"].name != "site"
            or paths["runtime_root"].parent != paths["site_root"].parent
            or len(set(paths.values())) != 4
            or any(paths[key].is_relative_to(paths[root]) or paths[root].is_relative_to(paths[key])
                   for key in ("cache_root", "temp_root") for root in ("runtime_root", "site_root"))
            or paths["cache_root"].is_relative_to(paths["temp_root"])
            or paths["temp_root"].is_relative_to(paths["cache_root"])):
        _fail("UNSAFE_ROOT_LAYOUT")
    recipe, tree = request["recipe"], request["tree"]
    recipe_keys = {"strategy", "python_version", "implementation", "abi_tag", "platform_tag", "bits",
                   "executable", "sys_path", "distributions", "imports"}
    if schema == 2:
        recipe_keys |= {"python_paths", "python_source"}
    _keys(recipe, recipe_keys)
    if (recipe["strategy"] != "embedded" or recipe["implementation"] != "cpython"
            or not isinstance(recipe["python_version"], str) or not _VERSION.fullmatch(recipe["python_version"])
            or recipe["abi_tag"] != "cp311" or recipe["platform_tag"] != "win_amd64"
            or type(recipe["bits"]) is not int or recipe["bits"] != 64
            or recipe["executable"] != "runtime/python.exe"
            or recipe["sys_path"] != ["runtime/python311.zip", "runtime", "site"]):
        _fail("INVALID_PYTHON_RECIPE")
    _keys(tree, {"files", "directories"})
    files, directories = tree["files"], tree["directories"]
    if (not isinstance(files, dict) or not 3 <= len(files) <= MAX_FILES
            or not isinstance(directories, list) or not 2 <= len(directories) <= MAX_DIRECTORIES):
        _fail("INVALID_TREE")
    aliases, total = set(), 0
    for relative, record in files.items():
        _relative(relative)
        _keys(record, {"sha256", "size_bytes"})
        _digest(record["sha256"])
        if (type(record["size_bytes"]) is not int or not 0 <= record["size_bytes"] <= MAX_FILE_BYTES
                or relative.casefold() in aliases or _forbidden(relative)):
            _fail("INVALID_TREE")
        aliases.add(relative.casefold())
        total += record["size_bytes"]
    if total > MAX_TREE_BYTES:
        _fail("TREE_LIMIT")
    directory_names = set()
    for relative in directories:
        _relative(relative, directory=True)
        if relative.casefold() in aliases or _forbidden(relative):
            _fail("INVALID_TREE")
        aliases.add(relative.casefold())
        directory_names.add(relative)
    if not {"runtime", "site"} <= directory_names:
        _fail("INVALID_TREE")
    for relative in (*files, *directories):
        parents = tuple(str(parent) for parent in PurePosixPath(relative).parents if str(parent) != ".")
        if not set(parents) <= directory_names:
            _fail("INVALID_TREE")
    if not {"runtime/python.exe", "runtime/python311.zip", "runtime/python311._pth"} <= files.keys():
        _fail("INVALID_TREE")
    if hashlib.sha256(canonical_bytes(tree)).hexdigest() != request["tree_digest"]:
        _fail("TREE_DIGEST_MISMATCH")
    python_paths, runtime_data = set(), set()
    if schema == 2:
        baseline, source = recipe["python_paths"], recipe["python_source"]
        _keys(source, {"path", "sha256", "size_bytes"})
        source_path = _absolute(source["path"])
        _digest(source["sha256"])
        if (type(source["size_bytes"]) is not int or not 0 < source["size_bytes"] <= MAX_SOURCE_BYTES
                or any(source_path.is_relative_to(path) for path in paths.values())):
            _fail("INVALID_PYTHON_SOURCE")
        if not isinstance(baseline, list) or not 3 <= len(baseline) <= MAX_SOURCE_MEMBERS:
            _fail("INVALID_PYTHON_BASELINE")
        for relative in baseline:
            _relative(relative)
            if (not relative.startswith("runtime/") or len(PurePosixPath(relative).parts) != 2
                    or relative not in files or relative in python_paths):
                _fail("INVALID_PYTHON_BASELINE")
            python_paths.add(relative)
        if baseline != sorted(python_paths) or not {"runtime/python.exe", "runtime/python311.zip",
                                                    "runtime/python311._pth"} <= python_paths:
            _fail("INVALID_PYTHON_BASELINE")
    distributions, imports = recipe["distributions"], recipe["imports"]
    if (not isinstance(distributions, list) or not 1 <= len(distributions) <= MAX_DISTRIBUTIONS
            or not isinstance(imports, list) or not 1 <= len(imports) <= MAX_IMPORTS):
        _fail("INVALID_RECIPE")
    names, metadata_dirs = set(), set()
    for distribution in distributions:
        distribution_keys = {"name", "version", "metadata_path", "record_path"}
        if schema == 2:
            distribution_keys.add("data_paths")
        _keys(distribution, distribution_keys)
        name, version = distribution["name"], distribution["version"]
        if (not isinstance(name, str) or not _NAME.fullmatch(name) or len(name) > 128 or name in names
                or not isinstance(version, str) or not re.fullmatch(r"[0-9][A-Za-z0-9.!+_-]{0,127}", version)):
            _fail("INVALID_DISTRIBUTION")
        names.add(name)
        metadata, record = distribution["metadata_path"], distribution["record_path"]
        _relative(metadata)
        _relative(record)
        parent = PurePosixPath(metadata).parent
        if (not metadata.startswith("site/") or not parent.name.endswith(".dist-info")
                or len(parent.parts) != 2 or parent in metadata_dirs
                or PurePosixPath(record).parent != parent
                or PurePosixPath(metadata).name != "METADATA" or PurePosixPath(record).name != "RECORD"
                or metadata not in files or record not in files):
            _fail("INVALID_DISTRIBUTION")
        metadata_dirs.add(parent)
        if schema == 2:
            data_paths = distribution["data_paths"]
            if not isinstance(data_paths, list) or len(data_paths) > MAX_FILES:
                _fail("INVALID_RUNTIME_DATA_OWNERSHIP")
            local_data = set()
            for relative in data_paths:
                _validate_data_payload(relative)
                if (relative not in files or relative in python_paths or relative in local_data
                        or relative in runtime_data):
                    _fail("INVALID_RUNTIME_DATA_OWNERSHIP")
                local_data.add(relative)
            if data_paths != sorted(local_data):
                _fail("INVALID_RUNTIME_DATA_OWNERSHIP")
            runtime_data |= local_data
    if schema == 2 and {relative for relative in files if relative.startswith("runtime/")} != python_paths | runtime_data:
        _fail("RUNTIME_OWNERSHIP_MISMATCH")
    if {PurePosixPath(path) for path in directories if path.endswith(".dist-info")} != metadata_dirs:
        _fail("DISTRIBUTION_INVENTORY_MISMATCH")
    import_names = set()
    for item in imports:
        _keys(item, {"name", "origin_path", "package_paths"})
        name, origin, package_paths = item["name"], item["origin_path"], item["package_paths"]
        if not isinstance(name, str) or not _IMPORT.fullmatch(name) or name in import_names:
            _fail("INVALID_IMPORT")
        import_names.add(name)
        _relative(origin)
        if (origin not in files or not origin.endswith((".py", ".pyd"))
                or not isinstance(package_paths, list) or len(package_paths) > 1):
            _fail("INVALID_IMPORT")
        for relative in package_paths:
            _relative(relative, directory=True)
            if relative not in directory_names or str(PurePosixPath(origin).parent) != relative:
                _fail("INVALID_IMPORT")
        candidates = []
        for root in ("runtime", "site"):
            for relative in files:
                parent, filename = relative.rsplit("/", 1)
                if (parent == root and (filename == name + ".py"
                    or re.fullmatch(re.escape(name) + r"(?:\.cp311-win_amd64)?\.pyd", filename))
                        or relative == root + "/" + name + "/__init__.py"):
                    candidates.append(relative)
        expected_packages = [str(PurePosixPath(origin).parent)] if origin.endswith("/__init__.py") else []
        if candidates != [origin] or package_paths != expected_packages:
            _fail("AMBIGUOUS_IMPORT_ORIGIN")
    return request


class _Information(ctypes.Structure):
    _fields_ = [("attributes", wintypes.DWORD), ("created", wintypes.FILETIME),
               ("accessed", wintypes.FILETIME), ("written", wintypes.FILETIME),
               ("volume", wintypes.DWORD), ("size_high", wintypes.DWORD), ("size_low", wintypes.DWORD),
               ("links", wintypes.DWORD), ("index_high", wintypes.DWORD), ("index_low", wintypes.DWORD)]


class _UnicodeString(ctypes.Structure):
    _fields_ = [("length", wintypes.USHORT), ("maximum", wintypes.USHORT), ("buffer", wintypes.LPWSTR)]


class _ObjectAttributes(ctypes.Structure):
    _fields_ = [("length", wintypes.ULONG), ("root", wintypes.HANDLE),
               ("name", ctypes.POINTER(_UnicodeString)), ("attributes", wintypes.ULONG),
               ("security", wintypes.LPVOID), ("quality", wintypes.LPVOID)]


class _IoStatus(ctypes.Structure):
    _fields_ = [("status", ctypes.c_void_p), ("information", ctypes.c_size_t)]


def _kernel_api():
    api = ctypes.WinDLL("kernel32", use_last_error=True)
    api.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                               wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    api.CreateFileW.restype = wintypes.HANDLE
    api.GetFileInformationByHandle.argtypes = [wintypes.HANDLE, ctypes.POINTER(_Information)]
    api.GetFileInformationByHandle.restype = wintypes.BOOL
    api.ReadFile.argtypes = [wintypes.HANDLE, wintypes.LPVOID, wintypes.DWORD,
                            ctypes.POINTER(wintypes.DWORD), wintypes.LPVOID]
    api.ReadFile.restype = wintypes.BOOL
    api.SetFilePointerEx.argtypes = [wintypes.HANDLE, ctypes.c_int64, ctypes.POINTER(ctypes.c_int64), wintypes.DWORD]
    api.SetFilePointerEx.restype = wintypes.BOOL
    api.CloseHandle.argtypes = [wintypes.HANDLE]
    api.CloseHandle.restype = wintypes.BOOL
    return api


def _directory_api():
    api = _kernel_api()
    native = ctypes.WinDLL("ntdll", use_last_error=True)
    native.NtCreateFile.argtypes = [ctypes.POINTER(wintypes.HANDLE), wintypes.DWORD,
        ctypes.POINTER(_ObjectAttributes), ctypes.POINTER(_IoStatus), ctypes.c_void_p,
        wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD]
    native.NtCreateFile.restype = ctypes.c_long
    api.NtCreateFile = native.NtCreateFile
    return api


class _Pin:
    def __init__(self, path, directory=False):
        self.path, self.directory, self.handle, self.api = path, directory, None, None
        try:
            if os.name == "nt":
                self.api = _kernel_api()
                flags = 0x00200000 | (0x02000000 if directory else 0)
                self.handle = self.api.CreateFileW(str(path), 0x81 if directory else 0x80000080,
                                                  1, None, 3, flags, None)
                if self.handle is None or self.handle == ctypes.c_void_p(-1).value:
                    self.handle = None
                    _fail("PIN_FAILED")
            else:
                flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
                if directory:
                    flags |= getattr(os, "O_DIRECTORY", 0)
                self.handle = os.open(path, flags)
            self.identity = self.current_identity()
            self.assert_identity()
        except BaseException:
            if not self.close():
                _RETAINED[id(self)] = self
                raise VerificationError("PIN_CLEANUP_PENDING", retained_owners=(self,)) from None
            raise VerificationError("PIN_FAILED") from None

    def create_directory(self, parent):
        """Create a new leaf and acquire its read-only handle in one NT call."""
        encoded = self.path.name.encode("utf-16-le")
        if not encoded or len(encoded) > 510:
            _fail("UNSAFE_PATH")
        text = ctypes.create_unicode_buffer(self.path.name, len(encoded) // 2 + 1)
        name = _UnicodeString(len(encoded), len(encoded) + 2, ctypes.cast(text, wintypes.LPWSTR))
        attributes = _ObjectAttributes(ctypes.sizeof(_ObjectAttributes), parent,
                                       ctypes.pointer(name), 0x40, None, None)
        output, status = wintypes.HANDLE(), _IoStatus()
        try:
            result = self.api.NtCreateFile(ctypes.byref(output), 0x100000 | 0x81,
                ctypes.byref(attributes), ctypes.byref(status), None, 0x10, 0x1, 2,
                0x1 | 0x20 | 0x00200000, None, 0)
        finally:
            # The lease already owns this pin, even if status/identity checks fail.
            if output.value not in (None, ctypes.c_void_p(-1).value):
                self.handle = output.value
        if (result & 0x80000000 or self.handle is None or status.information != 2):
            _fail("FRESH_CACHE_REQUIRED" if result & 0xFFFFFFFF == 0xC0000035
                  else "DIRECTORY_CREATE_FAILED")
        self.identity = self.current_identity()
        self.assert_identity()

    def current_identity(self):
        if self.api is not None:
            info = _Information()
            if not self.api.GetFileInformationByHandle(self.handle, ctypes.byref(info)):
                _fail("PIN_IDENTITY_CHANGED")
            if (info.attributes & 0x400 or bool(info.attributes & 0x10) != self.directory
                    or not self.directory and info.links != 1):
                _fail("UNSAFE_TREE_NODE")
            identity = (info.volume, info.index_high, info.index_low, info.size_high, info.size_low,
                        info.written.dwHighDateTime, info.written.dwLowDateTime)
            return identity[:3] if self.directory else identity
        info = os.fstat(self.handle)
        if (not (stat.S_ISDIR(info.st_mode) if self.directory else stat.S_ISREG(info.st_mode))
                or not self.directory and info.st_nlink != 1):
            _fail("UNSAFE_TREE_NODE")
        identity = (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
        return identity[:2] if self.directory else identity

    def assert_identity(self):
        if self.current_identity() != self.identity:
            _fail("PIN_IDENTITY_CHANGED")
        info = self.path.lstat()
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
            _fail("UNSAFE_TREE_NODE")
        if self.api is None:
            current = (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
            if current[:2] != self.identity[:2] or not self.directory and current != self.identity:
                _fail("PIN_IDENTITY_CHANGED")

    def read(self, maximum, *, capture=False, expected_size=None):
        self.assert_identity()
        if self.api is not None:
            if not self.api.SetFilePointerEx(self.handle, 0, None, 0):
                _fail("PIN_READ_FAILED")
        else:
            os.lseek(self.handle, 0, os.SEEK_SET)
        total, digest, blocks = 0, hashlib.sha256(), []
        while True:
            size = min(CHUNK_BYTES, maximum + 1 - total)
            if size <= 0:
                _fail("FILE_LIMIT")
            if self.api is not None:
                buffer, count = ctypes.create_string_buffer(size), wintypes.DWORD()
                if not self.api.ReadFile(self.handle, buffer, size, ctypes.byref(count), None):
                    _fail("PIN_READ_FAILED")
                data = buffer.raw[:count.value]
            else:
                data = os.read(self.handle, size)
            if not data:
                break
            total += len(data)
            if total > maximum:
                _fail("FILE_LIMIT")
            digest.update(data)
            if capture:
                blocks.append(data)
        self.assert_identity()
        if expected_size is not None and total != expected_size:
            _fail("FILE_SIZE_MISMATCH")
        return b"".join(blocks) if capture else digest.hexdigest()

    def prefix(self):
        self.assert_identity()
        if self.api is not None:
            if not self.api.SetFilePointerEx(self.handle, 0, None, 0):
                _fail("PIN_READ_FAILED")
            buffer, count = ctypes.create_string_buffer(4), wintypes.DWORD()
            if not self.api.ReadFile(self.handle, buffer, 4, ctypes.byref(count), None):
                _fail("PIN_READ_FAILED")
            data = buffer.raw[:count.value]
        else:
            os.lseek(self.handle, 0, os.SEEK_SET)
            data = os.read(self.handle, 4)
        self.assert_identity()
        return data

    def close(self):
        if self.handle is None:
            return True
        try:
            if self.api is not None:
                if not self.api.CloseHandle(self.handle):
                    return False
            else:
                os.close(self.handle)
            self.handle = None
            _RETAINED.pop(id(self), None)
            return True
        except OSError:
            return False


class VerificationLease:
    """A child-only read lease; parent retains its independent lease until exit."""

    def __init__(self):
        self.pins, self.by_path = [], {}

    def pin(self, path, directory=False):
        path = Path(path)
        if path not in self.by_path:
            pin = _Pin(path, directory)
            self.pins.append(pin)
            self.by_path[path] = pin
        return self.by_path[path]

    def ancestry(self, path):
        for parent in reversed(Path(path).parents):
            self.pin(parent, directory=True)

    def create_directory(self, path):
        if os.name != "nt":
            _fail("NATIVE_DIRECTORY_CREATION_REQUIRED")
        path = _absolute(str(path))
        self.ancestry(path)
        if path in self.by_path:
            _fail("FRESH_CACHE_REQUIRED")
        pin = _Pin.__new__(_Pin)
        pin.path, pin.directory, pin.handle, pin.api = path, True, None, _directory_api()
        self.pins.append(pin)
        self.by_path[path] = pin
        pin.create_directory(self.by_path[path.parent].handle)
        with os.scandir(path) as entries:
            if next(entries, None) is not None:
                _fail("FRESH_CACHE_NOT_EMPTY")
        return pin

    @property
    def cleanup_pending(self):
        return any(pin.handle is not None for pin in self.pins)

    def close(self):
        for pin in reversed(self.pins):
            if not pin.close():
                _RETAINED[id(self)] = self
                return False
        _RETAINED.pop(id(self), None)
        return True

    retry_cleanup = close


def _source_name(name):
    _relative("runtime/" + name)
    if (len(PurePosixPath(name).parts) != 1 or name != unicodedata.normalize("NFC", name)
            or any(0xD800 <= ord(char) <= 0xDFFF or char in '<>:"|?*' for char in name)
            or len(name.encode("utf-16-le", "surrogatepass")) > 510):
        _fail("PYTHON_SOURCE_MEMBER")
    return name


def _source_extra(extra):
    if len(extra) > 4096:
        _fail("PYTHON_SOURCE_FORMAT")
    cursor = 0
    while cursor < len(extra):
        if len(extra) - cursor < 4:
            _fail("PYTHON_SOURCE_FORMAT")
        kind, size = struct.unpack_from("<HH", extra, cursor)
        cursor += 4 + size
        if cursor > len(extra) or kind in (0x0001, 0x000D, 0x756E, 0x7075):
            _fail("PYTHON_SOURCE_FORMAT")


def _source_catalog(raw):
    """Bound metadata and local spans before ZipFile allocates any entries."""
    if raw[:4] != b"PK\x03\x04":
        _fail("PYTHON_SOURCE_FORMAT")
    end = raw.rfind(b"PK\x05\x06", max(0, len(raw) - 65557))
    if end < 0 or len(raw) - end < 22:
        _fail("PYTHON_SOURCE_FORMAT")
    _, disk, start_disk, disk_count, count, central_size, central_offset, comment = struct.unpack_from("<4s4H2LH", raw, end)
    if (disk or start_disk or disk_count != count or not 0 < count <= MAX_SOURCE_MEMBERS
            or not 0 < central_size <= MAX_SOURCE_CENTRAL_BYTES or central_offset < 30
            or central_offset + central_size != end or end + 22 + comment != len(raw)):
        _fail("PYTHON_SOURCE_FORMAT")
    catalog, aliases, spans, inflated = {}, set(), [], 0
    cursor = central_offset
    for _ in range(count):
        if end - cursor < 46 or raw[cursor:cursor + 4] != b"PK\x01\x02":
            _fail("PYTHON_SOURCE_FORMAT")
        values = struct.unpack_from("<4s6H3L5H2L", raw, cursor)
        _, _, needed, flags, compression, _, _, crc, packed_size, size, name_size, extra_size, comment_size, member_disk, _, attrs, offset = values
        body = cursor + 46
        next_cursor = body + name_size + extra_size + comment_size
        if (next_cursor > end or not 0 < name_size <= 1024 or needed > 20 or flags & ~0x80E
                or compression not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED) or member_disk
                or size > MAX_SOURCE_MEMBER_BYTES or packed_size > MAX_SOURCE_BYTES
                or attrs & (0x10 | 0x40 | 0x400)
                or stat.S_IFMT(attrs >> 16) not in (0, stat.S_IFREG) or (attrs >> 16) & 0o7000):
            _fail("PYTHON_SOURCE_MEMBER")
        encoded = raw[body:body + name_size]
        try:
            name = _source_name(encoded.decode("utf-8" if flags & 0x800 else "cp437"))
        except UnicodeError:
            _fail("PYTHON_SOURCE_MEMBER")
        alias = unicodedata.normalize("NFKC", name).casefold()
        if alias in aliases:
            _fail("PYTHON_SOURCE_MEMBER")
        aliases.add(alias)
        _source_extra(raw[body + name_size:body + name_size + extra_size])
        inflated += size
        if inflated > MAX_SOURCE_INFLATED_BYTES:
            _fail("PYTHON_SOURCE_LIMIT")
        if offset + 30 > central_offset or raw[offset:offset + 4] != b"PK\x03\x04":
            _fail("PYTHON_SOURCE_FORMAT")
        local = struct.unpack_from("<4s5H3L2H", raw, offset)
        _, local_needed, local_flags, local_method, _, _, local_crc, local_packed, local_size, local_name, local_extra = local
        data_start = offset + 30 + local_name + local_extra
        data_end = data_start + packed_size
        if (local_needed != needed or local_flags != flags or local_method != compression
                or local_name != name_size or data_end > central_offset
                or raw[offset + 30:offset + 30 + local_name] != encoded):
            _fail("PYTHON_SOURCE_FORMAT")
        _source_extra(raw[offset + 30 + local_name:data_start])
        if flags & 8:
            if (local_crc not in (0, crc) or local_packed not in (0, packed_size) or local_size not in (0, size)):
                _fail("PYTHON_SOURCE_FORMAT")
            signature = raw[data_end:data_end + 4] == b"PK\x07\x08"
            descriptor_start, descriptor_end = data_end + (4 if signature else 0), data_end + (16 if signature else 12)
            if (descriptor_end > central_offset
                    or struct.unpack_from("<3L", raw, descriptor_start) != (crc, packed_size, size)):
                _fail("PYTHON_SOURCE_FORMAT")
            data_end = descriptor_end
        elif (local_crc, local_packed, local_size) != (crc, packed_size, size):
            _fail("PYTHON_SOURCE_FORMAT")
        spans.append((offset, data_end))
        catalog[name] = (size, packed_size, offset, flags, compression, attrs)
        cursor = next_cursor
    if cursor != end:
        _fail("PYTHON_SOURCE_FORMAT")
    boundary = 0
    for first, last in sorted(spans):
        if first != boundary or last < first:
            _fail("PYTHON_SOURCE_FORMAT")
        boundary = last
    if boundary != central_offset:
        _fail("PYTHON_SOURCE_FORMAT")
    return catalog


def _python_source_baseline(request, lease):
    """Read only the explicit original ZIP; prove every baseline byte separately."""
    source = request["recipe"]["python_source"]
    path = Path(source["path"])
    lease.ancestry(path)
    pin = lease.pin(path)
    raw = pin.read(MAX_SOURCE_BYTES, capture=True, expected_size=source["size_bytes"])
    if hashlib.sha256(raw).hexdigest() != source["sha256"]:
        _fail("PYTHON_SOURCE_BYTES_MISMATCH")
    catalog, baseline = _source_catalog(raw), {}
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            entries = archive.infolist()
            if len(entries) != len(catalog):
                _fail("PYTHON_SOURCE_FORMAT")
            for entry in entries:
                if (entry.orig_filename != entry.filename or entry.filename not in catalog
                        or entry.is_dir() or (entry.file_size, entry.compress_size, entry.header_offset,
                            entry.flag_bits, entry.compress_type, entry.external_attr) != catalog[entry.filename]):
                    _fail("PYTHON_SOURCE_MEMBER")
                total, digest = 0, hashlib.sha256()
                with archive.open(entry) as stream:
                    while chunk := stream.read(CHUNK_BYTES):
                        total += len(chunk)
                        if total > entry.file_size or total > MAX_SOURCE_MEMBER_BYTES:
                            _fail("PYTHON_SOURCE_LIMIT")
                        digest.update(chunk)
                if total != entry.file_size:
                    _fail("PYTHON_SOURCE_BYTES_MISMATCH")
                expected = {"sha256": digest.hexdigest(), "size_bytes": total}
                if entry.filename == "python311._pth":
                    expected = {"sha256": hashlib.sha256(PATH_CONFIG).hexdigest(), "size_bytes": len(PATH_CONFIG)}
                baseline["runtime/" + entry.filename] = expected
    except (zipfile.BadZipFile, RuntimeError, NotImplementedError, ValueError):
        _fail("PYTHON_SOURCE_FORMAT")
    if (request["recipe"]["python_paths"] != sorted(baseline)
            or any(request["tree"]["files"].get(path) != expected for path, expected in baseline.items())):
        _fail("PYTHON_SOURCE_BASELINE_MISMATCH")
    pin.assert_identity()
    return pin


def _inventory(request, lease, *, verify_bytes=True):
    files, directories = {}, []
    for root in ("runtime", "site"):
        path = Path(request[root + "_root"])
        lease.ancestry(path)
        pending = [(root, path)]
        while pending:
            relative, current = pending.pop()
            lease.pin(current, directory=True)
            directories.append(relative)
            if len(directories) > MAX_DIRECTORIES:
                _fail("TREE_LIMIT")
            with os.scandir(current) as entries:
                for entry in entries:
                    name = relative + "/" + entry.name
                    _relative(name, directory=True)
                    info = entry.stat(follow_symlinks=False)
                    if stat.S_ISDIR(info.st_mode):
                        pending.append((name, Path(entry.path)))
                    elif stat.S_ISREG(info.st_mode):
                        files[name] = lease.pin(Path(entry.path))
                        if len(files) > MAX_FILES:
                            _fail("TREE_LIMIT")
                    else:
                        _fail("UNSAFE_TREE_NODE")
    if set(files) != set(request["tree"]["files"]) or set(directories) != set(request["tree"]["directories"]):
        _fail("TREE_INVENTORY_MISMATCH")
    if verify_bytes:
        for name, pin in files.items():
            record = request["tree"]["files"][name]
            if pin.read(record["size_bytes"], expected_size=record["size_bytes"]) != record["sha256"]:
                _fail("TREE_BYTES_MISMATCH")
    return files


def _metadata(request, files):
    evidence, owned = [], set()
    for item in request["recipe"]["distributions"]:
        raw = files[item["metadata_path"]].read(MAX_METADATA_BYTES, capture=True)
        try:
            metadata = BytesParser(policy=policy.compat32).parsebytes(raw)
            names, versions = metadata.get_all("Name", []), metadata.get_all("Version", [])
            if (metadata.defects or len(names) != 1 or len(versions) != 1
                    or re.sub(r"[-_.]+", "-", names[0]).lower() != item["name"]
                    or versions[0] != item["version"]):
                _fail("DISTRIBUTION_METADATA_MISMATCH")
        except (ValueError, TypeError, UnicodeError):
            _fail("DISTRIBUTION_METADATA_MISMATCH")
        raw_record = files[item["record_path"]].read(MAX_RECORD_BYTES, capture=True)
        paths = set()
        try:
            rows = csv.reader(io.StringIO(raw_record.decode("utf-8"), newline=""), strict=True)
            for index, row in enumerate(rows):
                if index >= MAX_FILES or len(row) != 3:
                    _fail("INVALID_DISTRIBUTION_RECORD")
                path, digest, size = row
                if path.startswith("../runtime/"):
                    relative = path[3:]
                    if request["schema_version"] != 2 or relative not in item["data_paths"]:
                        _fail("INVALID_DISTRIBUTION_RECORD")
                    _validate_data_payload(relative)
                else:
                    relative = "site/" + path
                    _relative(relative)
                if relative not in files or relative in paths or relative in owned:
                    _fail("INVALID_DISTRIBUTION_RECORD")
                paths.add(relative)
                expected = request["tree"]["files"][relative]
                if relative == item["record_path"]:
                    if digest or size:
                        _fail("INVALID_DISTRIBUTION_RECORD")
                else:
                    if (not re.fullmatch(r"[0-9]{1,12}", size) or int(size) != expected["size_bytes"]
                            or digest != "sha256=" + base64.urlsafe_b64encode(
                                bytes.fromhex(expected["sha256"])).rstrip(b"=").decode("ascii")):
                        _fail("INVALID_DISTRIBUTION_RECORD")
        except (ValueError, UnicodeError, csv.Error):
            _fail("INVALID_DISTRIBUTION_RECORD")
        if not {item["metadata_path"], item["record_path"]} <= paths:
            _fail("INVALID_DISTRIBUTION_RECORD")
        if request["schema_version"] == 2:
            data_paths = set(item["data_paths"])
            if {path for path in paths if path.startswith("runtime/")} != data_paths:
                _fail("RUNTIME_DATA_RECORD_MISMATCH")
            for path in data_paths:
                _validate_data_payload(path, files[path].prefix())
        owned |= paths
        evidence.append({**item, "metadata_sha256": hashlib.sha256(raw).hexdigest(),
                         "record_sha256": hashlib.sha256(raw_record).hexdigest()})
    expected_owned = {name for name in files if name.startswith("site/")}
    if request["schema_version"] == 2:
        expected_owned |= {path for item in request["recipe"]["distributions"] for path in item["data_paths"]}
    if owned != expected_owned:
        _fail("DISTRIBUTION_OWNERSHIP_MISMATCH")
    return evidence


def _architecture_api():
    api = ctypes.WinDLL("kernel32", use_last_error=True)
    api.GetCurrentProcess.argtypes = []
    api.GetCurrentProcess.restype = wintypes.HANDLE
    api.IsWow64Process2.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.WORD), ctypes.POINTER(wintypes.WORD)]
    api.IsWow64Process2.restype = wintypes.BOOL
    return api


def _process_machine():
    """Read the actual process ISA without trusting PROCESSOR_* environment."""
    if os.name != "nt":
        return ""
    try:
        api = _architecture_api()
        process, native = wintypes.WORD(), wintypes.WORD()
        if api.IsWow64Process2(api.GetCurrentProcess(), ctypes.byref(process), ctypes.byref(native)):
            return "AMD64" if (process.value or native.value) == 0x8664 else ""
    except (OSError, AttributeError):
        pass
    return ""


def _python_identity():
    return {
        "implementation": sys.implementation.name,
        "version": ".".join(str(value) for value in sys.version_info[:3]),
        "releaselevel": sys.version_info.releaselevel,
        "cache_tag": sys.implementation.cache_tag,
        "abi_tag": "cp311" if sys.version_info[:2] == (3, 11) else "",
        "platform_tag": "win_amd64" if os.name == "nt" and sys.platform == "win32"
                        and _process_machine() == "AMD64" else "",
        "bits": struct.calcsize("P") * 8,
        "executable": sys.executable,
        "prefixes": [sys.prefix, sys.base_prefix, sys.exec_prefix, sys.base_exec_prefix],
        "isolated": bool(sys.flags.isolated), "no_user_site": bool(sys.flags.no_user_site),
        "no_site": bool(sys.flags.no_site), "dont_write_bytecode": bool(sys.flags.dont_write_bytecode),
        "sys_path": list(sys.path),
    }


def _same_path(first, second):
    return os.path.normcase(os.path.normpath(str(first))) == os.path.normcase(os.path.normpath(str(second)))


def _check_python(request, files):
    identity, recipe = _python_identity(), request["recipe"]
    if (any(identity[key] != recipe[key] for key in ("implementation", "abi_tag", "platform_tag", "bits"))
            or identity["version"] != recipe["python_version"] or identity["releaselevel"] != "final"
            or identity["cache_tag"] != "cpython-311"
            or not all(identity[key] for key in ("isolated", "no_user_site", "no_site", "dont_write_bytecode"))
            or not _same_path(identity["executable"], _path(request, recipe["executable"]))
            or not all(_same_path(path, request["runtime_root"]) for path in identity["prefixes"])
            or len(identity["sys_path"]) != len(recipe["sys_path"])
            or not all(_same_path(actual, _path(request, expected)) for actual, expected
                       in zip(identity["sys_path"], recipe["sys_path"]))):
        _fail("PYTHON_ENVIRONMENT_MISMATCH")
    pth = files["runtime/python311._pth"].read(4096, capture=True)
    if pth not in (b"python311.zip\n.\n../site\n", b"python311.zip\r\n.\r\n../site\r\n"):
        _fail("INVALID_EMBEDDED_PATH_FILE")
    return {"implementation": "cpython", "version": recipe["python_version"], "abi_tag": "cp311",
            "platform_tag": "win_amd64", "bits": 64, "executable": recipe["executable"],
            "isolated": True, "no_user_site": True, "no_site": True, "dont_write_bytecode": True,
            "sys_path": list(recipe["sys_path"])}


def environment_variables(cache_root, temp_root):
    """Expected child-only cache variables; roots must be exclusively created."""
    cache, temporary = _absolute(str(cache_root)), _absolute(str(temp_root))
    result = {key: str(cache / suffix) for key, suffix in _CACHE_ENV.items()}
    result.update({"TEMP": str(temporary), "TMP": str(temporary)})
    return result


def _prepare_environment(request, lease):
    cache, temporary = Path(request["cache_root"]), Path(request["temp_root"])
    for key, value in os.environ.items():
        upper = key.upper()
        credential = (upper not in _CACHE_ENV and upper != "TOKENIZERS_PARALLELISM"
                      and any(marker in upper for marker in ("TOKEN", "PASSWORD", "SECRET", "CREDENTIAL", "API_KEY", "ACCESS_KEY")))
        python_override = upper.startswith(("PYTHON", "_PYTHON")) and upper != "PYTHONIOENCODING"
        if value and (credential or python_override or upper.endswith("_KEY")):
            _fail("AMBIENT_ENVIRONMENT_FORBIDDEN")
    expected = environment_variables(cache, temporary)
    for key, value in expected.items():
        if os.environ.get(key) and not _same_path(os.environ[key], value):
            _fail("AMBIENT_CACHE_FORBIDDEN")
    for path in (cache, temporary):
        lease.create_directory(path)
    for key, value in expected.items():
        os.environ[key] = value
    for key, value in {"HF_HUB_OFFLINE": "1", "TRANSFORMERS_OFFLINE": "1",
                       "HF_HUB_DISABLE_TELEMETRY": "1", "HF_HUB_DISABLE_IMPLICIT_TOKEN": "1",
                       "TOKENIZERS_PARALLELISM": "false", "DO_NOT_TRACK": "1",
                       "HF_TOKEN": "", "HUGGING_FACE_HUB_TOKEN": "",
                       "OPENBLAS_NUM_THREADS": "1", "OMP_NUM_THREADS": "1"}.items():
        os.environ[key] = value


@contextmanager
def _import_output():
    """Both Python and ordinary native stdout go to parent-bounded stderr."""
    sys.stdout.flush()
    saved = os.dup(1)
    try:
        os.dup2(2, 1)
        with redirect_stdout(sys.stderr):
            yield
        sys.stdout.flush()
    finally:
        os.dup2(saved, 1)
        os.close(saved)


def _import_evidence(request):
    evidence = []
    for item in request["recipe"]["imports"]:
        module = sys.modules.get(item["name"])
        origin = getattr(getattr(module, "__spec__", None), "origin", None)
        package_paths = list(getattr(module, "__path__", []))
        if (not isinstance(origin, str) or not _same_path(origin, _path(request, item["origin_path"]))
                or not _same_path(getattr(module, "__file__", ""), _path(request, item["origin_path"]))
                or len(package_paths) != len(item["package_paths"])
                or not all(_same_path(actual, _path(request, expected)) for actual, expected
                           in zip(package_paths, item["package_paths"]))):
            _fail("IMPORT_ORIGIN_MISMATCH")
        evidence.append({"name": item["name"], "origin_path": item["origin_path"],
                         "package_paths": list(item["package_paths"])})
    return evidence


def _imports(request):
    if any(item["name"] in sys.modules for item in request["recipe"]["imports"]):
        _fail("IMPORT_ALREADY_LOADED")
    with _import_output():
        for item in request["recipe"]["imports"]:
            try:
                spec = importlib.util.find_spec(item["name"])
                locations = list(getattr(spec, "submodule_search_locations", None) or [])
                if (not isinstance(getattr(spec, "origin", None), str)
                        or not _same_path(spec.origin, _path(request, item["origin_path"]))
                        or len(locations) != len(item["package_paths"])
                        or not all(_same_path(actual, _path(request, expected)) for actual, expected
                                   in zip(locations, item["package_paths"]))):
                    _fail("IMPORT_ORIGIN_MISMATCH")
                importlib.import_module(item["name"])
            except VerificationError:
                raise
            except BaseException:
                _fail("CONTROLLED_IMPORT_FAILED")
        return _import_evidence(request)


def verify(request_path, request_sha256):
    """Return bound child evidence; an owning parent must still confirm exit."""
    _digest(request_sha256)
    path, lease = _absolute(request_path), VerificationLease()
    try:
        lease.ancestry(path)
        raw = lease.pin(path).read(MAX_REQUEST_BYTES, capture=True)
        if hashlib.sha256(raw).hexdigest() != request_sha256:
            _fail("REQUEST_BYTES_MISMATCH")
        request = validate_request(_json(raw))
        if any(path.is_relative_to(Path(request[key])) for key in ("runtime_root", "site_root", "cache_root", "temp_root")):
            _fail("UNSAFE_REQUEST_LOCATION")
        source_pin = _python_source_baseline(request, lease) if request["schema_version"] == 2 else None
        files = _inventory(request, lease)
        distributions = _metadata(request, files)
        python = _check_python(request, files)
        _prepare_environment(request, lease)
        imports = _imports(request)
        python = _check_python(request, files)
        imports = _import_evidence(request)
        _inventory(request, lease, verify_bytes=False)
        if source_pin is not None:
            source = request["recipe"]["python_source"]
            if source_pin.read(MAX_SOURCE_BYTES, expected_size=source["size_bytes"]) != source["sha256"]:
                _fail("PYTHON_SOURCE_BYTES_MISMATCH")
        for pin in lease.pins:
            pin.assert_identity()
        if not lease.close():
            raise VerificationError("PIN_CLEANUP_PENDING", retained_owners=(lease,))
        return {"schema_version": request["schema_version"], "request_sha256": request_sha256,
                "contract_digest": request["contract_digest"], "recipe_digest": request["recipe_digest"],
                "tree_digest": request["tree_digest"], "python": python, "distributions": distributions,
                "imports": imports, "cleanup_confirmed": True, "success": True}
    except BaseException as error:
        owners = tuple(getattr(error, "retained_owners", ()))
        if lease not in owners and not lease.close():
            owners += (lease,)
        code = error.code if isinstance(error, VerificationError) else "ENVIRONMENT_VERIFICATION_FAILED"
        raise VerificationError(code, retained_owners=owners) from None


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--request", required=True)
    parser.add_argument("--request-sha256", required=True)
    args = parser.parse_args(argv)
    try:
        result = verify(args.request, args.request_sha256)
    except VerificationError as error:
        result = {"schema_version": 1, "request_sha256": None, "contract_digest": None,
                  "recipe_digest": None, "tree_digest": None, "success": False,
                  "error": error.code, "cleanup_confirmed": not error.retained_owners}
    sys.stdout.write(canonical_bytes(result).decode("ascii") + "\n")
    sys.stdout.flush()
    return 0 if result["success"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
