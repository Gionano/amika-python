"""The installer carries preferences, never download authorization."""

import json

import pytest

from amika.setup.installer_handoff import (
    HANDOFF_FILENAME, ComponentExit, InstallerHandoff, clear_installer_handoff, read_installer_handoff,
    write_installer_handoff,
)
from amika.ui.probe_cleanup import dispose_probe_roots


def test_handoff_roundtrip_and_clear_only_matching_request(tmp_path):
    assert read_installer_handoff(tmp_path) is None
    handoff = InstallerHandoff(('sdcpp', 'bge'), 'cuda12', str(tmp_path / '模型 📦'))
    path = write_installer_handoff(tmp_path, handoff)
    assert path == tmp_path / HANDOFF_FILENAME
    assert read_installer_handoff(tmp_path) == handoff
    assert json.loads(path.read_text(encoding='utf-8')) == {
        'schemaVersion': 1, 'engines': ['sdcpp', 'bge'], 'sdcppVariant': 'cuda12',
        'storageDir': handoff.storage_dir,
    }
    replacement = InstallerHandoff(('bge',), 'auto', None)
    write_installer_handoff(tmp_path, replacement)
    clear_installer_handoff(tmp_path, expected=handoff)
    assert read_installer_handoff(tmp_path) == replacement
    clear_installer_handoff(tmp_path)
    clear_installer_handoff(tmp_path)
    assert read_installer_handoff(tmp_path) is None


def test_utf8_bom_and_ordered_deduplication(tmp_path):
    payload = {'schemaVersion': 1, 'engines': ['bge', 'sdcpp', 'bge']}
    (tmp_path / HANDOFF_FILENAME).write_text(json.dumps(payload) + '\r\n', encoding='utf-8-sig')
    assert read_installer_handoff(tmp_path) == InstallerHandoff(('bge', 'sdcpp'), 'auto', None)


@pytest.mark.parametrize('change', [
    {'schemaVersion': True}, {'schemaVersion': 1.0}, {'schemaVersion': 2}, {'engines': []},
    {'engines': 'sdcpp'}, {'engines': ['bge', 'unknown']}, {'engines': [{}]},
    {'sdcppVariant': 'cpu'}, {'sdcppVariant': None}, {'storageDir': r'\\host\share'},
    {'storageDir': 'relative'}, {'storageDir': 123}, {'storageDir': ''},
    {'downloadConsent': True}, {'licenseKeys': []}, {'source': 'https://example.invalid'},
])
def test_handoff_ignores_invalid_values_and_unknown_fields(tmp_path, change):
    data = {'schemaVersion': 1, 'engines': ['sdcpp'], **change}
    (tmp_path / HANDOFF_FILENAME).write_text(json.dumps(data), encoding='utf-8')
    assert read_installer_handoff(tmp_path) is None


@pytest.mark.parametrize('raw', [
    b'\xff', b'{', b'null', b'[]', b'[' * 2000 + b']' * 2000,
    b'{"schemaVersion":1,"engines":["bge"],"engines":["sdcpp"]}',
    b'{"schemaVersion":1,"engines":["sdcpp"]}'.ljust(8193),
])
def test_corrupt_duplicate_or_oversized_payload_never_blocks_startup(tmp_path, raw):
    path = tmp_path / HANDOFF_FILENAME
    path.write_bytes(raw)
    assert read_installer_handoff(tmp_path) is None
    assert path.read_bytes() == raw


def test_bad_write_does_not_replace_an_earlier_selection(tmp_path):
    good = InstallerHandoff(('sdcpp',), 'vulkan', None)
    write_installer_handoff(tmp_path, good)
    for invalid in (InstallerHandoff((), 'auto', None), InstallerHandoff(('sdcpp',), 'cpu', None),
                    InstallerHandoff(('bge',), 'auto', 'relative')):
        with pytest.raises(ValueError):
            write_installer_handoff(tmp_path, invalid)
        assert read_installer_handoff(tmp_path) == good


@pytest.fixture
def app():
    from PySide6.QtWidgets import QApplication
    return QApplication.instance() or QApplication(['handoff-tests'])


def test_form_handoff_requests_only_review_without_exposing_paths(app, tmp_path):
    from amika.ui.engine_settings_form import EngineSettingsForm

    form = EngineSettingsForm(language='en')
    requested = []
    form.action_requested.connect(lambda *args: requested.append(args))
    try:
        models = tmp_path / 'AI models'
        form.apply_handoff(InstallerHandoff(('sdcpp',), 'vulkan', str(models)))
        assert form.choices() == {'engine': 'sdcpp', 'variant': 'vulkan'}
        assert form.storage_dir == str(models) and str(models) in form.storage_path_label.text()
        assert not form.download_consent.isChecked() and not form.request_install()
        assert requested == [('plan', {'engine': 'sdcpp', 'variant': 'vulkan'})]
        assert not models.exists()
    finally:
        form.close()
        assert dispose_probe_roots([form], cleanup_confirmed=form.close_runtime(), application=app)


@pytest.mark.parametrize('dismiss', ['continue', 'escape', 'close'])
def test_handoff_dialog_review_queue_and_exit_without_consent(tmp_path, app, dismiss):
    from amika.core.paths import AppPaths
    from amika.setup.engine_hardware import EngineHardware
    from amika.setup.engine_runtime import EngineSettingsRuntime
    from amika.ui.engine_settings_window import EngineSettingsWindow
    from test_engine_runtime import Installer, wait

    paths, models = AppPaths(tmp_path), tmp_path / 'Models'
    handoff = InstallerHandoff(('sdcpp', 'comfyui', 'bge'), 'vulkan', str(models))
    path = write_installer_handoff(tmp_path, handoff)
    assert read_installer_handoff(tmp_path) == handoff
    installer, probes = Installer(), []

    def hardware(root, **kwargs):
        probes.append(root)
        return EngineHardware(gpu_vendor='nvidia', free_bytes=80 * 1024**3)

    def runtime(**kwargs):
        return EngineSettingsRuntime(**kwargs, hardware_probe=hardware,
                                     installer_factory=lambda root: installer)

    window = EngineSettingsWindow(paths, language='id', runtime_factory=runtime, handoff=handoff)
    try:
        form = window.form
        window.show()
        wait(window.runtime)
        assert form.plan['variant'] == 'vulkan' and probes == [models]
        assert '80.0 GiB' in form.storage_path_label.text()
        assert '11.3 GiB' in form.summary.toPlainText() and '34.4 GiB' in form.summary.toPlainText()
        assert 'sd.cpp' in window.banner.text() and 'BGE' in window.banner.text()
        assert window.continue_button.text() == 'Lanjut ke Amika'
        assert not form.download_consent.isChecked() and not form.install_button.isEnabled()
        assert not form.license_consent.isChecked()
        assert path.exists() and not paths.settings_file.exists() and not models.exists()
        window.next_button.click()
        wait(window.runtime)
        assert form.engine.currentData() == 'comfyui' and form.plan['ready']
        assert 'ComfyUI' in window.banner.text() and len(form.plan['licenses']) == 42
        assert not form.license_consent.isChecked()
        assert not form.download_consent.isChecked() and not form.install_button.isEnabled()
        window.next_button.click()
        wait(window.runtime)
        assert form.engine.currentData() == 'bge' and form.variant.currentData() == 'auto'
        assert not form.download_consent.isEnabled() and not form.plan['ready']
        assert probes == [models] * 3
        window.next_button.click()
        wait(window.runtime)
        assert form.engine.currentData() == 'sdcpp' and form.plan['variant'] == 'vulkan'
        assert not form.download_consent.isChecked() and not installer.calls
        if dismiss == 'continue':
            window.continue_button.click()
        elif dismiss == 'escape':
            window.reject()
        else:
            window.close()
        assert window.closed
    finally:
        assert dispose_probe_roots([window], cleanup_confirmed=window.shutdown(), application=app)
    assert not path.exists() and not models.exists() and not paths.settings_file.exists()


@pytest.mark.parametrize('action, expected', [
    ('dismiss', ComponentExit.INCOMPLETE), ('skip', ComponentExit.SKIPPED),
    ('fail', ComponentExit.FAILED), ('partial', ComponentExit.INCOMPLETE),
    ('both', ComponentExit.INSTALLED),
])
def test_installer_only_summary_and_pending_recovery(tmp_path, app, action, expected):
    from amika.core.paths import AppPaths
    from amika.setup.engine_hardware import EngineHardware
    from amika.setup.engine_runtime import EngineSettingsRuntime
    from amika.ui.engine_settings_window import EngineSettingsWindow
    from test_engine_runtime import Installer, wait

    class SimulatedInstaller(Installer):
        def install(self, *args, **kwargs):
            if action == 'fail':
                raise OSError('synthetic failure')
            return super().install(*args, **kwargs)

    installer = SimulatedInstaller()

    def runtime(**kwargs):
        return EngineSettingsRuntime(**kwargs, hardware_probe=lambda *a, **kw: EngineHardware(
            gpu_vendor='nvidia', free_bytes=80 * 1024**3), installer_factory=lambda root: installer)

    selection = InstallerHandoff(('comfyui', 'sdcpp'), 'vulkan')
    pending = write_installer_handoff(tmp_path, selection)
    window = EngineSettingsWindow(AppPaths(tmp_path), installer_only=True, handoff=selection,
                                  runtime_factory=runtime)
    try:
        window.show()
        form = window.form
        wait(window.runtime)
        keys = tuple(item['key'] for item in form.plan['licenses'])
        assert len(keys) == 42 and form.license_area.isReadOnly()
        assert '42' in form.license_options.toggle.text() and '42.' in form.license_area.toPlainText()
        assert not form.license_consent.isChecked() and not form.download_consent.isChecked()
        assert not installer.calls and not form.request_install()
        if action in ('fail', 'partial', 'both'):
            form.license_consent.setChecked(True)
            assert not form.request_install()
            form.download_consent.setChecked(True)
            assert form.request_install()
            wait(window.runtime)
            if action != 'fail':
                assert installer.calls[-1][3].license_keys == keys
                assert installer.calls[-1][4] is True
            window.next_button.click()
            wait(window.runtime)
            assert form.plan['variant'] == 'vulkan'
            assert not form.license_consent.isChecked() and not form.download_consent.isChecked()
            if action == 'both':
                form.license_consent.setChecked(True)
                form.download_consent.setChecked(True)
                assert form.request_install()
                wait(window.runtime)
        if action == 'dismiss':
            window.reject()
        else:
            window.continue_button.click()
            assert window.pages.currentIndex() == 1 and not window.closed
            assert set(window.result_labels) == set(selection.engines)
            window.set_language('id')
            assert window.heading.text() == 'Ringkasan pemasangan'
            window.back_button.click()
            assert window.pages.currentIndex() == 0 and pending.exists()
            window.continue_button.click()
            window.continue_button.click()
        assert window.closed and window.exit_code() == expected
    finally:
        assert dispose_probe_roots([window], cleanup_confirmed=window.shutdown(), application=app)
    assert pending.exists() == (expected in (ComponentExit.INCOMPLETE, ComponentExit.FAILED))
    if pending.exists():
        assert read_installer_handoff(tmp_path) == selection


def test_installer_only_success_requires_a_verified_synthetic_receipt(tmp_path, app):
    from amika.core.paths import AppPaths
    from amika.setup.engine_runtime import EngineSettingsRuntime
    from amika.ui.engine_settings_window import EngineSettingsWindow
    from test_engine_install import fixture
    from test_engine_runtime import wait

    plan, manifest, store, installer, _, transport = fixture(tmp_path)

    def runtime(**kwargs):
        return EngineSettingsRuntime(**kwargs, hardware_probe=lambda *a, **kw: plan.hardware,
            manifest_loader=lambda: manifest, installer_factory=lambda root: installer)

    selection = InstallerHandoff(('sdcpp',), 'vulkan')
    pending = write_installer_handoff(tmp_path, selection)
    window = EngineSettingsWindow(AppPaths(tmp_path), installer_only=True, handoff=selection,
                                  runtime_factory=runtime)
    try:
        window.show()
        wait(window.runtime)
        assert not transport.requests and window.exit_code() == ComponentExit.INCOMPLETE
        window.form.license_consent.setChecked(True)
        window.form.download_consent.setChecked(True)
        assert window.form.request_install()
        wait(window.runtime, timeout=10)
        assert window.form.transfer.bar.value() == 100
        assert store.selected_plan('sdcpp', 'vulkan', manifest=manifest) == plan
        assert installer.inspect(plan).plan_digest == plan.digest
        window.continue_button.click()
        assert window.result_labels['sdcpp'].text() == 'Installed and verified'
        window.continue_button.click()
        assert window.exit_code() == ComponentExit.INSTALLED
    finally:
        assert dispose_probe_roots([window], cleanup_confirmed=window.shutdown(), application=app)
    assert not pending.exists()


def test_storage_picker_draft_confirmation_and_revert(app, tmp_path, monkeypatch):
    from amika.core.paths import AppPaths
    from amika.settings.service import SettingsService
    from amika.setup.engine_runtime import EngineSettingsRuntime
    from amika.ui.engine_settings_form import EngineSettingsForm, QFileDialog
    from test_engine_runtime import Installer, fixture_plan, wait

    target = tmp_path / 'Models'
    service = SettingsService(AppPaths(tmp_path))
    service.set_language('en', 0)
    owner = EngineSettingsRuntime(root=tmp_path, manifest_loader=lambda: None,
        hardware_probe=lambda *args, **kwargs: 'fixture', planner=lambda *a, **kw: fixture_plan(),
        installer_factory=lambda root: Installer())
    form = EngineSettingsForm(runtime=owner)
    try:
        form.engine.setCurrentIndex(form.engine.findData('sdcpp'))
        assert form.request_plan()
        wait(owner)
        assert form.plan and form.plan['licenses']
        form.download_consent.setChecked(True)
        monkeypatch.setattr(QFileDialog, 'getExistingDirectory', lambda *args, **kwargs: str(target))
        form.choose_storage_button.click()
        wait(owner)
        assert form.plan is None and not form.download_consent.isChecked()
        assert form.storage_dir == str(target) and owner.reviewed_digest is None
        assert 'GiB' in form.storage_path_label.text() and not target.exists()
        assert 'engines' not in service.read()
        assert form.save_storage_button.isEnabled()
        form.save_storage_button.click()
        wait(owner)
        assert service.read()['engines']['storageDir'] == str(target)
        assert not form.save_storage_button.isEnabled()
        form.default_storage_button.click()
        wait(owner)
        assert owner.storage_root == tmp_path and service.read()['engines']['storageDir'] == str(target)
        form.save_storage_button.click()
        wait(owner)
        assert service.read()['engines']['storageDir'] is None
        assert service.read()['ui'] == {'language': 'en'}
    finally:
        assert dispose_probe_roots([form, owner], cleanup_confirmed=form.shutdown(), application=app)


def test_launcher_opens_review_before_normal_setup_and_ignores_corrupt_data(tmp_path, app, monkeypatch):
    from amika.__main__ import _review_installer_components
    from amika.core.paths import AppPaths

    paths, calls = AppPaths(tmp_path), []

    class Dialog:
        def __init__(self, selected_paths, *, handoff):
            assert selected_paths == paths
            calls.append(handoff)

        def exec(self):
            calls.append('modal')

    monkeypatch.setattr('amika.ui.engine_settings_window.EngineSettingsWindow', Dialog)
    assert _review_installer_components(app, paths, read_installer_handoff(tmp_path)) is None
    (tmp_path / HANDOFF_FILENAME).write_bytes(b'{')
    assert _review_installer_components(app, paths, read_installer_handoff(tmp_path)) is None
    handoff = InstallerHandoff(('bge',))
    write_installer_handoff(tmp_path, handoff)
    original = app.quitOnLastWindowClosed()
    assert isinstance(_review_installer_components(app, paths, read_installer_handoff(tmp_path)), Dialog)
    assert app.quitOnLastWindowClosed() == original
    assert calls == [handoff, 'modal']


def test_setup_source_keeps_core_default_and_uses_review_only_contract():
    from pathlib import Path

    source = (Path(__file__).resolve().parents[1] / 'packaging' / 'amika.iss').read_text('utf-8-sig')
    types = source.split('[Types]', 1)[1].split('[Components]', 1)[0]
    assert types.strip().startswith('Name: "minimal"')
    components = source.split('[Components]', 1)[1].split('[Files]', 1)[0].splitlines()
    entries = {line.split('"')[1]: line for line in components if line.startswith('Name:')}
    assert 'fixed' in entries['core'] and 'minimal' in entries['core']
    assert 'bge' not in entries
    for name in ('sdcpp', 'comfyui', r'sdcpp\auto', r'sdcpp\cuda12', r'sdcpp\vulkan'):
        assert 'minimal' not in entries[name]
        if '\\' in name:
            assert 'exclusive' in entries[name]
    run = source.split('[Run]', 1)[1].split('[UninstallRun]', 1)[0]
    assert run.count('skipifsilent') == 2 and '--install-components' not in run
    assert '--component-setup-only' not in run and '--after-component-setup' in run
    step = source.split('procedure CurStepChanged', 1)[1].split('procedure CurUninstallStepChanged', 1)[0]
    assert 'ssPostInstall' in step and 'WizardSilent' in step and 'not HasOptionalComponents' in step
    assert step.index('WriteComponentSelection') < step.index('--component-setup-only')
    assert 'ewWaitUntilTerminated' in step and 'case ExitCode of' in step
    selection = 'sdcpp or comfyui'
    assert f'Components: {selection}' in run and f'Components: not ({selection})' in run
    assert '''Engines := Engines + '"comfyui"';''' in source
    assert HANDOFF_FILENAME in source and 'WizardSilent' in source
    assert 'GetSpaceOnDisk64' in source and 'CreateInputDirPage' in source
    assert 'downloadConsent' not in source and 'licenseKeys' not in source


@pytest.mark.parametrize('operation', ['install', 'save_storage'])
def test_continuing_never_silently_aborts_an_approved_operation(app, tmp_path, monkeypatch, operation):
    from threading import Event

    from amika.core.paths import AppPaths
    from amika.settings.service import SettingsService
    from amika.setup.engine_hardware import EngineHardware
    from amika.setup.engine_runtime import EngineSettingsRuntime
    from amika.ui.engine_settings_window import EngineSettingsWindow
    from test_engine_runtime import Installer, wait

    started, release = Event(), Event()
    installer = Installer()
    save = SettingsService.set_engine_storage_dir
    install = installer.install

    def block(action, *args, **kwargs):
        started.set()
        assert release.wait(5)
        return action(*args, **kwargs)

    if operation == 'install':
        monkeypatch.setattr(installer, 'install', lambda *a, **kw: block(install, *a, **kw))
    else:
        monkeypatch.setattr(SettingsService, 'set_engine_storage_dir', lambda *a, **kw: block(save, *a, **kw))

    def factory(**kwargs):
        return EngineSettingsRuntime(**kwargs, hardware_probe=lambda *a, **kw: EngineHardware(
            gpu_vendor='nvidia', free_bytes=80 * 1024**3), installer_factory=lambda root: installer)

    handoff = InstallerHandoff(('sdcpp',), 'vulkan', str(tmp_path / 'Models'))
    pending = write_installer_handoff(tmp_path, handoff)
    dialog = EngineSettingsWindow(AppPaths(tmp_path), handoff=handoff, runtime_factory=factory)
    saved = []
    dialog.settings_saved.connect(saved.append)
    try:
        dialog.show()
        form = dialog.form
        wait(dialog.runtime)
        if operation == 'install':
            form.license_consent.setChecked(True)
            form.download_consent.setChecked(True)
            form.install_button.click()
        else:
            form.save_storage_button.click()
        assert started.wait(2)
        if operation == 'install':
            dialog.runtime.tick()
            assert len(saved) == 1 and saved[0]['engines']['storageDir'] == handoff.storage_dir
        assert not dialog.continue_button.isEnabled() and form.cancel_button.isEnabled()
        dialog.continue_button.click()
        dialog.reject()
        dialog.close()
        assert dialog.isVisible() and not dialog.closed and pending.exists()
        release.set()
        wait(dialog.runtime)
        assert len(saved) == 1
        assert dialog.continue_button.isEnabled()
        dialog.continue_button.click()
        assert dialog.closed
    finally:
        release.set()
        assert dispose_probe_roots([dialog], cleanup_confirmed=dialog.shutdown(), application=app)
    assert not pending.exists()


def test_smoke_review_has_a_deadline_even_with_a_pending_request(app, tmp_path, monkeypatch):
    from amika.__main__ import _review_installer_components
    from amika.core.paths import AppPaths
    from amika.setup.engine_hardware import EngineHardware
    from amika.setup.engine_runtime import EngineSettingsRuntime
    from PySide6.QtCore import QTimer

    from amika.ui.engine_settings_window import EngineSettingsWindow

    class FixtureDialog(EngineSettingsWindow):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs, runtime_factory=lambda **kw: EngineSettingsRuntime(
                **kw, hardware_probe=lambda *a, **kw: EngineHardware(free_bytes=80 * 1024**3)))
            self.watchdog = QTimer(self)
            self.watchdog.setSingleShot(True)
            self.watchdog.timeout.connect(self.reject)
            self.watchdog.start(2000)

    monkeypatch.setattr('amika.ui.engine_settings_window.EngineSettingsWindow', FixtureDialog)
    handoff = InstallerHandoff(('sdcpp',), 'vulkan', str(tmp_path / 'models'))
    write_installer_handoff(tmp_path, handoff)
    dialog = _review_installer_components(app, AppPaths(tmp_path), handoff, smoke_ms=100)
    assert dialog.closed and dialog.watchdog.isActive() and not dialog.form.download_consent.isChecked()
    assert dispose_probe_roots([dialog], cleanup_confirmed=dialog.shutdown(), application=app)
    assert not (tmp_path / 'models').exists()


@pytest.mark.parametrize('invalid', [{'review_hardware': None}, {'review_hardware': {'free_bytes': 'invalid'}},
                                      ['invalid']])
def test_malformed_review_events_cannot_confirm_storage(tmp_path, app, invalid):
    from amika.ui.engine_settings_form import EngineSettingsForm

    form = EngineSettingsForm()
    try:
        assert form.apply_handoff(InstallerHandoff(('sdcpp',), 'auto', str(tmp_path)))
        form._event({'status': 'ok', 'operation': 'plan', 'request_id': None, 'value': invalid})
        assert not form._storage_checked and form.plan is None and not form.install_button.isEnabled()
    finally:
        assert dispose_probe_roots([form], cleanup_confirmed=form.shutdown(), application=app)


@pytest.mark.parametrize('prototype,folder', [(True, 'AmikaPythonPrototype'), (False, 'Amika')])
def test_frozen_entrypoint_uses_its_own_installer_data_and_marker(tmp_path, monkeypatch, prototype, folder):
    from pathlib import Path
    import runpy
    import sys

    from amika import __main__ as launcher
    from amika.desktop import uninstall_data

    entry = 'entrypoint.py' if prototype else 'release_entrypoint.py'
    marker, launches = [], []
    monkeypatch.setattr(sys, 'frozen', True, raising=False)
    monkeypatch.setattr(sys, 'platform', 'win32')
    monkeypatch.setenv('LOCALAPPDATA', str(tmp_path))
    monkeypatch.setattr('multiprocessing.freeze_support', lambda: None)
    monkeypatch.setattr(uninstall_data, 'hold_launcher_marker',
                        lambda *, prototype: marker.append(prototype))

    def launch(*, prototype=True):
        launches.append(launcher._launcher_paths(None, prototype=prototype))
        return 0

    monkeypatch.setattr(launcher, 'main', launch)
    handoff = InstallerHandoff(('sdcpp',), 'auto')
    write_installer_handoff(tmp_path / folder, handoff)
    with pytest.raises(SystemExit) as result:
        runpy.run_path(str(Path(__file__).resolve().parents[1] / 'packaging' / entry), run_name='__main__')
    assert result.value.code == 0 and marker == [prototype]
    assert launches[0].root == tmp_path / folder
    assert read_installer_handoff(launches[0].root) == handoff
    assert launcher._launcher_paths(tmp_path / 'explicit', prototype=prototype).root == tmp_path / 'explicit'
    assert marker == [prototype, prototype]
