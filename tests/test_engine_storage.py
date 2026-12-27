"""Custom model storage remains separate from settings and prior installations."""

import json
from pathlib import Path
from threading import Event, get_ident
from types import SimpleNamespace

import pytest

from amika.core.paths import AppPaths
from amika.pap.contracts import PapError
from amika.pap.providers.managed import ComfyUiManagedProvider, ManagedSdAdmission
from amika.settings.schema import SettingsError, empty_settings, validate_document
from amika.settings.service import SettingsService
from amika.setup.doctor import run_setup_doctor
from amika.setup.engine_hardware import EngineHardware
from amika.setup.engine_runtime import EngineSettingsRuntimeError
from amika.setup.engine_storage import (
    read_configured_storage_dir, resolve_engine_storage_root, validate_engine_storage_path,
)
from test_engine_runtime import Installer, owners as owners, review, wait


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


def test_review_disk_install_and_receipts_bound_to_one_folder(tmp_path, owners):
    root, other = tmp_path / 'chosen', tmp_path / 'second'
    SettingsService(AppPaths(tmp_path)).set_engine_storage_dir(str(root), 0)
    seen, installer, main_thread = [], Installer(), get_ident()

    def hardware(path, *, cancel):
        assert get_ident() != main_thread
        seen.append(('probe', path))
        return 'fixture'

    def factory(path):
        seen.append(('store', path))
        return installer

    owner = owners(hardware_probe=hardware, installer_factory=factory)
    plan = review(owner)
    assert owner.storage_root == root
    owner.submit('install', plan_digest=plan['digest'], download_consent=True,
                 accepted_license_keys=tuple(item['key'] for item in plan['licenses']))
    with pytest.raises(EngineSettingsRuntimeError, match='owns its worker'):
        owner.set_storage_root(other)
    wait(owner)
    assert installer.calls[0][0] == 'install'
    assert seen == [('probe', root), ('store', root), ('store', root)]
    owner.set_storage_root(other)
    assert owner.reviewed_digest is None
    with pytest.raises(EngineSettingsRuntimeError) as error:
        owner.submit('inspect', plan_digest=plan['digest'])
    assert error.value.code == 'PLAN_REQUIRED'
    review(owner)
    assert seen[-2:] == [('probe', other), ('store', other)]
    assert resolve_engine_storage_root(tmp_path) == root
    owner.set_storage_root(None)
    review(owner)
    assert seen[-2:] == [('probe', tmp_path), ('store', tmp_path)]


def test_constructor_override_and_setter_are_lexical(tmp_path, owners, monkeypatch):
    target = tmp_path / 'Models'

    def forbidden(*args, **kwargs):
        raise AssertionError('Qt performed storage I/O')

    with monkeypatch.context() as patch:
        for method in ('open', 'lstat', 'stat', 'resolve'):
            patch.setattr(Path, method, forbidden)
        owner = owners(storage_root=target)
        assert owner.storage_root == target
        with pytest.raises(EngineSettingsRuntimeError):
            owner.set_storage_root('relative')
        owner.set_storage_root(target / 'new')
    review(owner)
    assert owner.storage_root == target / 'new'


def test_pap_memory_and_doctor_read_same_custom_store(tmp_path, monkeypatch):
    from amika.ui.memory_control import _runtime

    paths, target = AppPaths(tmp_path), tmp_path / 'Models'
    settings = SettingsService(paths).set_engine_storage_dir(str(target), 0)
    marker = target / '.engines' / 'selected-sdcpp.json'
    marker.parent.mkdir(parents=True)
    marker.write_bytes(b'bad receipt')
    probes = []
    monkeypatch.setattr('amika.setup.doctor.probe_hardware',
                        lambda path: probes.append(path) or EngineHardware(free_bytes=10**12))
    before = set(tmp_path.rglob('*'))
    report = run_setup_doctor(tmp_path, engine='sdcpp')
    assert probes == [target] and report['engines']['sdcpp']['receipt']['errors']
    assert str(target) not in json.dumps(report)
    assert set(tmp_path.rglob('*')) == before
    selected = []

    def lookup(self, engine, **kwargs):
        selected.append((engine, self.data_root))

    monkeypatch.setattr('amika.setup.engine_store.EngineInstallStore.selected_plan', lookup)
    with pytest.raises(PapError):
        ManagedSdAdmission(tmp_path).acquire(Event())
    with pytest.raises(PapError):
        ComfyUiManagedProvider({}, data_root=tmp_path)._launch()
    monkeypatch.setattr('amika.memory.runtime.MemoryRuntime',
                        lambda *args, managed_bge_factory: managed_bge_factory)
    monkeypatch.setattr('amika.setup.engine_manifest.load_default_manifest',
                        lambda: SimpleNamespace(contracts=[SimpleNamespace(engine='bge', variant='cpu')]))
    start = _runtime(paths, None, {**settings, 'memory': {'managedEmbedding': True}})
    assert start(Event()) is None
    assert selected == [(engine, target) for engine in ('sdcpp', 'comfyui', 'bge')]


@pytest.mark.parametrize('case', ['other_editor', 'missing_license', 'accepted'])
def test_install_commits_folder_only_after_current_approval(tmp_path, owners, case):
    service = SettingsService(AppPaths(tmp_path))
    target, installer, events = tmp_path / 'selected', Installer(), []
    owner = owners(storage_root=target, installer_factory=lambda root: installer)
    owner.event.connect(events.append)
    plan = review(owner)
    assert 'engines' not in service.read()
    if case == 'other_editor':
        service.set_engine_storage_dir(str(tmp_path / 'elsewhere'), 0)
    keys = tuple(item['key'] for item in plan['licenses']) if case != 'missing_license' else ()
    owner.submit('install', plan_digest=plan['digest'], accepted_license_keys=keys,
                 download_consent=True)
    wait(owner)
    assert str(target) not in repr(events)
    if case == 'accepted':
        assert events[-1]['status'] == 'ok' and installer.calls
        assert resolve_engine_storage_root(tmp_path) == target
    elif case == 'missing_license':
        assert events[-1]['code'] == 'LICENSE_ACCEPTANCE_REQUIRED' and not installer.calls
        assert 'engines' not in service.read()
    else:
        assert events[-1]['code'] == 'STALE_PLAN' and not installer.calls
        assert resolve_engine_storage_root(tmp_path) == tmp_path / 'elsewhere'
