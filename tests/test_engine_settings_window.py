"""Optional engine dialogs preserve drafts and retain unconfirmed workers."""

import os
import time

import pytest
from PySide6.QtWidgets import QApplication, QDialog, QWidget

from amika.core.paths import AppPaths
from amika.ui.engine_settings_window import EngineSettingsWindow
from amika.ui.probe_cleanup import dispose_probe_roots
from amika.ui.settings_window import SettingsWindow
from amika.ui.setup_window import SetupWindow

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')


@pytest.fixture
def app():
    return QApplication.instance() or QApplication(['engine-dialog-tests'])


def wait(app, predicate):
    deadline = time.monotonic() + 5
    while not predicate() and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(.005)
    assert predicate()


class Owner:
    def __init__(self, **kwargs):
        self.clean = False
        self.closes = 0
        self.root = kwargs['root']

    def close(self, timeout=0):
        self.closes += 1
        return self.clean

    def shutdown(self, timeout=0):
        return self.clean


class Form(QWidget):
    def __init__(self, *, runtime, parent, language):
        super().__init__(parent)
        self.runtime = runtime

    def close_runtime(self):
        return self.runtime.close()


class Dialog(QDialog):
    def __init__(self, paths, parent, *, language):
        super().__init__(parent)
        self.paths, self.language = paths, language
        self.closed = False
        self.clean = False

    def closeEvent(self, event):
        self.closed = True
        event.accept()

    def shutdown(self, timeout=0):
        return self.clean


def test_dialog_retains_actual_owner_after_close_until_exit(app, tmp_path):
    paths = AppPaths(tmp_path)
    window = EngineSettingsWindow(paths, runtime_factory=Owner, form_factory=Form)
    window.show()
    window.close()
    assert window.closed and window.retained_owners == [window.runtime]
    assert not window.shutdown(timeout=0)
    window.runtime.clean = True
    assert window.shutdown(timeout=0) and not window.retained_owners
    assert dispose_probe_roots([window], cleanup_confirmed=True, application=app)
    assert list(tmp_path.iterdir()) == []


def test_default_idle_runtime_dialog_closes_without_io_or_retained_owner(app, tmp_path):
    window = EngineSettingsWindow(AppPaths(tmp_path))
    window.show()
    window.close()
    assert window.closed and not window.retained_owners
    assert window.shutdown(timeout=0)
    assert list(tmp_path.iterdir()) == []
    assert dispose_probe_roots([window, window.runtime], cleanup_confirmed=True, application=app)


def test_completed_work_runtime_is_reparented_before_window_disposal(app, tmp_path):
    from amika.setup.engine_hardware import EngineHardware
    from amika.setup.engine_runtime import EngineSettingsRuntime

    def factory(**kwargs):
        return EngineSettingsRuntime(**kwargs, hardware_probe=lambda root: EngineHardware(
            gpu_vendor='any', free_bytes=10**15))
    window = EngineSettingsWindow(AppPaths(tmp_path), runtime_factory=factory)
    window.runtime.submit('plan', engine='sdcpp', variant='vulkan')
    wait(app, lambda: not window.runtime.work_pending)
    window.close()
    wait(app, lambda: window.shutdown(timeout=0))
    assert window.runtime.parent() is window
    assert dispose_probe_roots([window, window.runtime], cleanup_confirmed=True, application=app)


@pytest.mark.parametrize('kind', ['settings', 'setup'])
def test_explicit_dialog_preserves_drafts_and_blocks_reopen_during_cleanup(app, tmp_path, kind):
    paths = AppPaths(tmp_path)
    host = (SettingsWindow(paths, engine_window_factory=Dialog) if kind == 'settings' else
            SetupWindow(paths, engine_window_factory=Dialog))
    try:
        if kind == 'settings':
            wait(app, lambda: host.ready and not host.busy)
            form = host.forms.form('voice')
        else:
            wait(app, lambda: host._settings_ready and not host.avatar_runtime.busy)
            form = host.optional_forms.form('voice')
            assert len(host._engine_buttons) == 2
        checkbox = form.checkboxes['voiceEnabled']
        checkbox.setChecked(True)
        before = form.values()
        assert host.engine_window is None and not host._engine_owners
        assert host.open_engines()
        first = host.engine_window
        assert host.open_engines() and host.engine_window is first
        assert form.values() == before and form.dirty
        first.close()
        assert not host.open_engines() and host.engine_window is first
        first.clean = True
        assert host.open_engines() and host.engine_window is not first
        assert form.values() == before and form.dirty
        host.engine_window.clean = True
    finally:
        for owner in host._engine_owners:
            owner.clean = True
        clean = (host.shutdown(timeout=3) if kind == 'settings' else
                 host.shutdown_avatar_loading(timeout=3))
        assert clean
        assert dispose_probe_roots([host], cleanup_confirmed=True, application=app)


def test_settings_shutdown_reports_engine_cleanup_failure(app, tmp_path):
    host = SettingsWindow(AppPaths(tmp_path), engine_window_factory=Dialog)
    try:
        wait(app, lambda: host.ready and not host.busy)
        assert host.open_engines()
        owner = host.engine_window
        assert not host.shutdown(timeout=3)
        assert owner in host.retained_owners
        owner.clean = True
        assert host.shutdown(timeout=3)
    finally:
        if host.engine_window is not None:
            host.engine_window.clean = True
        assert host.shutdown(timeout=3)
        assert dispose_probe_roots([host], cleanup_confirmed=True, application=app)


@pytest.mark.parametrize('kind', ['settings', 'setup'])
def test_saved_folder_refreshes_only_clean_host_drafts(app, tmp_path, kind):
    from amika.settings.service import SettingsService

    paths = AppPaths(tmp_path)
    saved_folder = tmp_path / 'existing'
    SettingsService(paths).set_engine_storage_dir(str(saved_folder), 0)
    host = SettingsWindow(paths) if kind == 'settings' else SetupWindow(paths)
    try:
        if kind == 'settings':
            wait(app, lambda: host.ready and not host.busy)
            voice = host.forms.form('voice')
            versions = host._versions
        else:
            wait(app, lambda: host._settings_ready and not host.avatar_runtime.busy)
            voice = host.optional_forms.form('voice')
            versions = host._step_versions
        voice.checkboxes['voiceEnabled'].setChecked(True)
        assert host.open_engines()
        widget = host.engine_window.form
        wait(app, lambda: widget.storage_dir == str(saved_folder) and not widget.runtime.busy)
        assert 'GiB' in widget.storage_path_label.text()
        assert widget.set_storage_dir(tmp_path / 'new')
        wait(app, lambda: widget.save_storage_button.isEnabled())
        widget.save_storage_button.click()
        wait(app, lambda: not widget.runtime.busy)
        assert host.document['engines']['storageDir'] == str(tmp_path / 'new')
        assert voice.dirty and versions['voice'] == 1 and versions['hearing'] == 2
    finally:
        assert host.shutdown(3) if kind == 'settings' else host.shutdown_avatar_loading(3)
        assert dispose_probe_roots([host], cleanup_confirmed=True, application=app)
