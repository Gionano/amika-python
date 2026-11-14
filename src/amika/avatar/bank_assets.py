"""Pinned snapshots of an explicitly selected authored animation bank folder.

Admission and loading belong in an owned filesystem/renderer child. Imports and
wire admission perform no I/O, asset discovery, GUI work or native execution.
Files stay read-only; returned JSON/curve/SVG copies are immutable Python data.
"""

from collections.abc import Mapping
from contextlib import contextmanager, ExitStack
from dataclasses import dataclass, field
import hashlib
import json
import os
from pathlib import Path
import re
import stat
from types import MappingProxyType

from .emotion_banks import BankBundleError, EmotionBundle, bank_references, parse_emotion_bundle
from .file_worker import FileWireError, _json
from .model import ModelValidationError
from .physics import _pin_cache
from .snapshot import _identity, _read_pin


BANK_ASSET_PROFILE = "amika-authored-bank-v1"
MAX_BANK_FILES = 290
MAX_METADATA_BYTES = 512 * 1024
MAX_JSON_BYTES = 8 * 1024 * 1024
MAX_SVG_BYTES = 256 * 1024
MAX_TOTAL_BYTES = 32 * 1024 * 1024
MAX_PATH_BYTES = 32768
_ASSETS_ADMITTED = object()
_METADATA_NAMES = ("banks.json", "effects.json")
_HASH = re.compile(r"[0-9a-f]{64}")
_NAME = re.compile(r"[A-Za-z0-9_./-]{1,240}")
_CODES = frozenset({"invalid_bank_selection", "unsafe_bank_path", "bank_unavailable",
    "bank_limit", "bank_changed", "invalid_bank_document", "invalid_bank_svg"})


class BankAssetError(ValueError):
    """Bounded admission code; never retain paths or selected document contents."""

    def __init__(self, code="invalid_bank_selection"):
        self.code = code if code in _CODES else "invalid_bank_selection"
        super().__init__(self.code)


def _directory(value):
    if not isinstance(value, (str, Path)):
        raise BankAssetError()
    try:
        text = str(value)
        encoded = text.encode("utf-8")
    except (UnicodeError, ValueError):
        raise BankAssetError() from None
    path = Path(text)
    if not encoded or len(encoded) > MAX_PATH_BYTES or "\0" in text:
        raise BankAssetError()
    if not path.is_absolute() or ".." in path.parts:
        raise BankAssetError("unsafe_bank_path")
    return path


def _name(value):
    if (type(value) is not str or _NAME.fullmatch(value) is None or value.startswith("/")
            or any(part in ("", ".", "..") for part in value.split("/"))):
        raise BankAssetError("unsafe_bank_path")
    if value not in _METADATA_NAMES and not value.endswith((".exp3.json", ".motion3.json")):
        if re.fullmatch(r"effects/[a-z-]+\.svg", value) is None:
            raise BankAssetError("unsafe_bank_path")
    return value


def _limit(name):
    return MAX_METADATA_BYTES if name in _METADATA_NAMES else (
        MAX_SVG_BYTES if name.endswith(".svg") else MAX_JSON_BYTES)


@dataclass(frozen=True)
class BankFile:
    name: str
    size: int
    sha256: str

    def __post_init__(self):
        name = _name(self.name)
        if type(self.size) is not int or not 1 <= self.size <= _limit(name):
            raise BankAssetError("bank_limit")
        if type(self.sha256) is not str or _HASH.fullmatch(self.sha256) is None:
            raise BankAssetError()


def _manifest_hash(files):
    data = {"profile": BANK_ASSET_PROFILE, "files": [
        {"name": item.name, "size": item.size, "sha256": item.sha256} for item in files]}
    return hashlib.sha256(json.dumps(data, sort_keys=True, separators=(",", ":"),
        allow_nan=False).encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class BankSelection:
    directory: Path
    files: tuple[BankFile, ...]
    sha256: str

    def __post_init__(self):
        object.__setattr__(self, "directory", _directory(self.directory))
        if (type(self.files) is not tuple or not 2 <= len(self.files) <= MAX_BANK_FILES
                or any(type(item) is not BankFile for item in self.files)):
            raise BankAssetError()
        names = tuple(item.name for item in self.files)
        if (names != tuple(sorted(names)) or len(set(name.casefold() for name in names)) != len(names)
                or not set(_METADATA_NAMES) <= set(names)):
            raise BankAssetError()
        if sum(item.size for item in self.files) > MAX_TOTAL_BYTES:
            raise BankAssetError("bank_limit")
        if (type(self.sha256) is not str or _HASH.fullmatch(self.sha256) is None
                or self.sha256 != _manifest_hash(self.files)):
            raise BankAssetError()


@dataclass(frozen=True)
class BankAssets:
    selection: BankSelection
    bundle: EmotionBundle
    svg_sources: Mapping = field(repr=False)
    _admission: object = field(default=None, repr=False, compare=False)

    def __post_init__(self):
        if (self._admission is not _ASSETS_ADMITTED
                or type(self.selection) is not BankSelection or type(self.bundle) is not EmotionBundle
                or not isinstance(self.svg_sources, MappingProxyType)
                or set(self.svg_sources) != set(self.bundle.effects)
                or any(type(data) is not bytes for data in self.svg_sources.values())):
            raise BankAssetError()


def bank_selection_to_wire(selection):
    """Bounded JSON-ready metadata only, without reading the selected directory."""
    selection = _selection_value(selection)
    return {"profile": BANK_ASSET_PROFILE, "directory": str(selection.directory),
        "sha256": selection.sha256, "files": [
            {"name": item.name, "size": item.size, "sha256": item.sha256} for item in selection.files]}


def bank_selection_from_wire(value):
    if (type(value) is not dict or set(value) != {"profile", "directory", "sha256", "files"}
            or value["profile"] != BANK_ASSET_PROFILE or type(value["directory"]) is not str
            or type(value["files"]) is not list or not 2 <= len(value["files"]) <= MAX_BANK_FILES):
        raise BankAssetError()
    files = []
    for item in value["files"]:
        if type(item) is not dict or set(item) != {"name", "size", "sha256"}:
            raise BankAssetError()
        files.append(BankFile(item["name"], item["size"], item["sha256"]))
    return BankSelection(_directory(value["directory"]), tuple(files), value["sha256"])


def _selection_value(selection):
    if type(selection) is not BankSelection:
        raise BankAssetError()
    return BankSelection(selection.directory, selection.files, selection.sha256)


def _canonical(directory):
    try:
        if directory.resolve(strict=True) != directory or not directory.is_dir():
            raise BankAssetError("unsafe_bank_path")
    except RuntimeError:
        raise BankAssetError("unsafe_bank_path") from None
    except OSError:
        raise BankAssetError("bank_unavailable") from None


def _read(directory, name, pins, pinned_directories, records, expected):
    name = _name(name)
    path = directory / name
    if len(str(path).encode("utf-8")) > MAX_PATH_BYTES:
        raise BankAssetError("bank_limit")
    if path.parent not in pinned_directories:
        pins.enter_context(_pin_cache(path.parent))
        pinned_directories.add(path.parent)
    stream = pins.enter_context(_read_pin(path, snapshot_file=True))
    before = os.fstat(stream.fileno())
    remaining = MAX_TOTAL_BYTES - sum(item.size for item in records.values())
    limit = min(_limit(name), remaining)
    if not stat.S_ISREG(before.st_mode) or not 1 <= before.st_size <= limit:
        raise BankAssetError("bank_limit")
    data = stream.read(limit + 1)
    if (len(data) != before.st_size or _identity(before) != _identity(os.fstat(stream.fileno()))):
        raise BankAssetError("bank_changed")
    item = BankFile(name, len(data), hashlib.sha256(data).hexdigest())
    if expected is not None and expected.get(name) != item:
        raise BankAssetError("bank_changed")
    records[name] = item
    return data


def _svg(data):
    # Qt imports in native_comics are function-local; this admission is pure.
    from .native_comics import SvgValidationError, validate_svg
    try:
        return validate_svg(data).data
    except SvgValidationError:
        raise BankAssetError("invalid_bank_svg") from None


def _load(directory, pins, expected=None):
    pins.enter_context(_pin_cache(directory))
    _canonical(directory)
    pinned_directories, records = {directory}, {}
    config, effects = (_json(_read(directory, name, pins, pinned_directories, records, expected))
        for name in _METADATA_NAMES)
    references = bank_references(config)
    if (len(references) + 2 > MAX_BANK_FILES
            or len({name.casefold() for name in references}) != len(references)):
        raise BankAssetError("bank_limit")
    documents = {name: _json(_read(directory, name, pins, pinned_directories, records, expected))
        for name in references}
    bundle = parse_emotion_bundle(config, effects, documents)
    svg_names = tuple(dict.fromkeys(item["file"] for item in bundle.effects.values()))
    names = (*_METADATA_NAMES, *references, *svg_names)
    if len(names) > MAX_BANK_FILES or len({name.casefold() for name in names}) != len(names):
        raise BankAssetError("bank_limit")
    if expected is not None and set(expected) != set(names):
        raise BankAssetError("bank_changed")
    svg_files = {name: _svg(_read(directory, name, pins, pinned_directories, records, expected))
        for name in svg_names}
    svg_sources = {identity: svg_files[item["file"]] for identity, item in bundle.effects.items()}
    files = tuple(sorted(records.values(), key=lambda item: item.name))
    selection = BankSelection(directory, files, _manifest_hash(files))
    return BankAssets(selection, bundle, MappingProxyType(svg_sources), _ASSETS_ADMITTED)


@contextmanager
def _pinned(directory, expected=None):
    yielded = False
    try:
        _canonical(directory)
        with ExitStack() as pins:
            assets = _load(directory, pins, expected)
            yielded = True
            yield assets
    except BankAssetError:
        raise
    except (BankBundleError, FileWireError):
        if yielded:
            raise
        raise BankAssetError("invalid_bank_document") from None
    except ModelValidationError:
        if yielded:
            raise
        raise BankAssetError("unsafe_bank_path") from None
    except OSError:
        if yielded:
            raise
        raise BankAssetError("bank_unavailable") from None


def prepare_bank_selection(directory):
    """Capture immutable provenance in an owned preparation child, never a GUI slot."""
    with _pinned(_directory(directory)) as assets:
        return assets.selection


@contextmanager
def pin_bank_assets(selection):
    """Keep selected source ancestry/files pinned until native symbol users close."""
    selection = _selection_value(selection)
    expected = {item.name: item for item in selection.files}
    with _pinned(selection.directory, expected) as assets:
        if assets.selection != selection:
            raise BankAssetError("bank_changed")
        yield assets
