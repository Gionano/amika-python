"""Custom model storage remains separate from settings and prior installations."""

from pathlib import Path
from types import SimpleNamespace

import pytest

from amika.core.paths import AppPaths
from amika.settings.schema import SettingsError, empty_settings, validate_document
from amika.settings.service import SettingsService
from amika.setup.engine_storage import (
    read_configured_storage_dir, resolve_engine_storage_root, validate_engine_storage_path,
)


def test_dedicated_folder_and_default_do_not_create_storage(tmp_path):
    data, custom = tmp_path / 'data', tmp_path / 'drive' / 'Amika Models'
    assert validate_engine_storage_path(str(custom)) == custom.resolve()
    assert resolve_engine_storage_root(data) == data.resolve()
    assert resolve_engine_storage_root(data, str(custom)) == custom.resolve()
    assert not data.exists() and not custom.exists()


@pytest.mark.parametrize('bad', [
    '', 'relative/models', '.', '..', 'C:\\', 'C:drive', r'\\server\share\models',
    '//server/share/models', r'\\?\C:\models', r'C:\Amika\..\other', 'C:\\Amika\\trailing ',
    'C:\\Amika\\bad\x00dir', r'C:\Models.\more', r'C:\con.txt', r'C:\dir:alternate',
    r'C:\Models\a*b', r'C:\Windows\System32', 42,
])
def test_reject_non_local_or_ambiguous_paths(bad):
    with pytest.raises(ValueError):
        validate_engine_storage_path(bad)
    with pytest.raises(SettingsError):
        validate_document({**empty_settings(), 'engines': {'storageDir': bad}}, persisted=True)


def test_reject_existing_file_and_reparse_ancestry(tmp_path, monkeypatch):
    folder, file = tmp_path / 'directory', tmp_path / 'file'
    folder.mkdir()
    file.touch()
    for path in (file, file / 'models'):
        with pytest.raises(ValueError):
            validate_engine_storage_path(str(path))
    original = Path.lstat

    def reparse(path):
        info = original(path)
        if path == folder:
            return SimpleNamespace(st_mode=info.st_mode, st_file_attributes=0x400)
        return info

    monkeypatch.setattr(Path, 'lstat', reparse)
    with pytest.raises(ValueError):
        validate_engine_storage_path(str(folder / 'models'))


def test_transaction_preserves_settings_and_legacy_files(tmp_path):
    service = SettingsService(AppPaths(tmp_path))
    target = tmp_path / 'other drive' / '魔女'
    before = service.save_form('personality', {'personality': {'mode': 'default'}}, 0)
    assert 'engines' not in before
    marker = tmp_path / '.engines' / 'original'
    marker.parent.mkdir()
    marker.write_bytes(b'old installation')
    after = service.set_engine_storage_dir(str(target), before['version'])
    assert after == {**before, 'engines': {'storageDir': str(target)}, 'version': 2}
    assert read_configured_storage_dir(tmp_path) == str(target)
    assert resolve_engine_storage_root(tmp_path) == target
    assert resolve_engine_storage_root(tmp_path, str(tmp_path)) == tmp_path
    with pytest.raises(SettingsError) as error:
        service.set_engine_storage_dir(None, before['version'])
    assert error.value.code == 'CONFLICT'
    service.set_engine_storage_dir(None, after['version'])
    assert read_configured_storage_dir(tmp_path) is None
    assert resolve_engine_storage_root(tmp_path) == tmp_path
    assert marker.read_bytes() == b'old installation' and not target.exists()
    for bad in ({'unexpected': 1}, None, {'storageDir': []}):
        with pytest.raises(SettingsError):
            validate_document({**empty_settings(), 'engines': bad}, persisted=True)
