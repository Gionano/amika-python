"""Bounded, local-only component choices shared with the Windows installer."""

from dataclasses import dataclass
from enum import IntEnum
import json
from pathlib import Path
import stat

from amika.core.files import StorageError, atomic_write, read_bounded
from .engine_storage import validate_engine_storage_path

HANDOFF_FILENAME = 'pending-installer-components.json'
_LIMIT = 8 * 1024
_FIELDS = {'schemaVersion', 'engines', 'sdcppVariant', 'storageDir'}


class ComponentExit(IntEnum):
    """Process contract shared with the interactive Inno Setup step."""

    INSTALLED = 0
    SKIPPED = 10
    INCOMPLETE = 11
    FAILED = 12
    INVALID_HANDOFF = 13


def component_exit(results):
    """Report success only when every selected engine passed admission."""
    states = set(results.values())
    if states == {'installed'}:
        return ComponentExit.INSTALLED
    if 'failed' in states:
        return ComponentExit.FAILED
    if states == {'skipped'}:
        return ComponentExit.SKIPPED
    return ComponentExit.INCOMPLETE


@dataclass(frozen=True)
class InstallerHandoff:
    engines: tuple[str, ...]
    sdcpp_variant: str = 'auto'
    storage_dir: str | None = None


def _unique(items):
    result = dict(items)
    if len(result) != len(items):
        raise ValueError('Duplicate installer field.')
    return result


def _parse(value) -> InstallerHandoff:
    if (type(value) is not dict or set(value) - _FIELDS
            or type(value.get('schemaVersion')) is not int or value['schemaVersion'] != 1):
        raise ValueError('Invalid component setup document.')
    engines = value.get('engines')
    variant = value.get('sdcppVariant', 'auto')
    folder = value.get('storageDir')
    if (type(engines) is not list or not engines
            or any(name not in ('sdcpp', 'comfyui', 'bge') for name in engines)
            or variant not in ('auto', 'cuda12', 'vulkan')):
        raise ValueError('Invalid component selection.')
    if folder is not None:
        folder = str(validate_engine_storage_path(folder))
    return InstallerHandoff(tuple(dict.fromkeys(engines)), variant, folder)


def read_installer_handoff(data_root: Path) -> InstallerHandoff | None:
    """Missing or damaged setup preferences must never stop the normal launcher."""
    path = Path(data_root) / HANDOFF_FILENAME
    try:
        info = path.lstat()
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                or getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
            return None
        raw = read_bounded(path, _LIMIT)
        if raw:
            return _parse(json.loads(raw.decode('utf-8-sig'), object_pairs_hook=_unique))
    except (OSError, ValueError, StorageError, RecursionError):
        pass
    return None


def write_installer_handoff(data_root: Path, handoff: InstallerHandoff) -> Path:
    if not isinstance(handoff, InstallerHandoff) or type(handoff.engines) is not tuple:
        raise ValueError('Invalid component selection.')
    value = {'schemaVersion': 1, 'engines': list(handoff.engines),
             'sdcppVariant': handoff.sdcpp_variant, 'storageDir': handoff.storage_dir}
    checked = _parse(value)
    value.update(engines=checked.engines, storageDir=checked.storage_dir)
    raw = json.dumps(value, ensure_ascii=False).encode('utf-8')
    if len(raw) > _LIMIT:
        raise ValueError('Component selection is too large.')
    path = Path(data_root) / HANDOFF_FILENAME
    atomic_write(path, raw)
    return path


def clear_installer_handoff(data_root: Path, *, expected: InstallerHandoff | None = None) -> None:
    if expected is None or read_installer_handoff(data_root) == expected:
        (Path(data_root) / HANDOFF_FILENAME).unlink(missing_ok=True)
