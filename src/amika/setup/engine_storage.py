"""Resolve the selected engine volume without moving installations or reading secrets."""

import ctypes
import json
import os
from pathlib import Path, PureWindowsPath
import re
import stat

from amika.core.files import StorageError, read_bounded


def parse_engine_storage_path(value: str) -> Path:
    """Lexical checks only, safe for settings validation and the Qt thread."""
    if (type(value) is not str or not value or len(value) > 4096
            or value.startswith(('\\', '//')) or '..' in value.replace('\\', '/').split('/')):
        raise ValueError('Invalid model storage folder.')
    path = Path(value)
    if (not path.is_absolute() or path == Path(path.anchor)
            or os.name == 'nt' and not re.fullmatch('[A-Za-z]:', path.drive)):
        raise ValueError('A dedicated local model storage folder is required.')
    for part in path.parts[1:]:
        if (part.endswith(('.', ' ')) or re.search(r'[\x00-\x1f<>:"|?*]', part)
                or PureWindowsPath(part).is_reserved() or len(part.encode('utf-16-le')) > 510):
            raise ValueError('Invalid model storage folder name.')
    if os.name == 'nt' and path.parts[1].casefold() in {
            'windows', 'program files', 'program files (x86)', 'system volume information', '$recycle.bin'}:
        raise ValueError('Select a personal model storage folder.')
    return path


def validate_engine_storage_path(value: str) -> Path:
    """Check the local drive and each existing directory before accessing the store."""
    path = parse_engine_storage_path(value)
    try:
        if os.name == 'nt':
            drive_type = ctypes.windll.kernel32.GetDriveTypeW
            drive_type.argtypes = [ctypes.c_wchar_p]
            drive_type.restype = ctypes.c_uint
            if drive_type(path.anchor) not in (2, 3, 6):  # removable, fixed or RAM disk
                raise ValueError('Model storage requires an available local drive.')
        for directory in (*reversed(path.parents), path, path / '.engines'):
            try:
                info = directory.lstat()
            except FileNotFoundError:
                break
            if (not stat.S_ISDIR(info.st_mode)
                    or getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
                raise ValueError('Model storage must use plain directories.')
    except OSError:
        raise ValueError('Model storage is unavailable.') from None
    return path


def read_configured_storage_dir(data_root: Path) -> str | None:
    """Read only the bounded public document. Diagnostics must not create locks or backups."""
    from amika.settings.schema import SETTINGS_LIMIT, SettingsError, validate_document

    path = Path(data_root) / 'settings.json'
    try:
        try:
            info = path.lstat()
        except FileNotFoundError:
            return None
        if (not stat.S_ISREG(info.st_mode)
                or getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
            raise ValueError('Invalid settings file.')
        data = read_bounded(path, SETTINGS_LIMIT)
        if data is None:
            return None
        document = validate_document(json.loads(data.decode('utf-8')), persisted=True)
        return document.get('engines', {}).get('storageDir')
    except (OSError, ValueError, SettingsError, StorageError, RecursionError):
        raise ValueError('Could not read model storage settings.') from None


def resolve_engine_storage_root(data_root: Path, configured_path: str | None = None) -> Path:
    """Explicit choice, otherwise saved choice, otherwise the original app data folder."""
    if configured_path is None:
        configured_path = read_configured_storage_dir(data_root)
    return validate_engine_storage_path(str(data_root) if configured_path is None else configured_path)
