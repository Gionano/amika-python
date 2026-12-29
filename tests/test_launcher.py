import json
import os
from pathlib import Path
import subprocess
import sys

import pytest


def test_failed_smoke_report_does_not_leave_gui_running(tmp_path):
    result = subprocess.run(
        [sys.executable, "-m", "amika", "--data-dir", str(tmp_path / "data"),
         "--smoke-test", "100", "--report", str(tmp_path)],
        cwd=Path(__file__).resolve().parents[1],
        env={**os.environ, "QT_QPA_PLATFORM": "offscreen"},
        capture_output=True, text=True, timeout=10,
    )
    assert result.returncode == 1
    assert json.loads(result.stdout.strip())["code"] == "REPORT_STORAGE"
    assert str(tmp_path) not in result.stdout + result.stderr


def test_direct_chat_loads_isolated_settings_and_closes_owners(tmp_path):
    result = subprocess.run(
        [sys.executable, '-m', 'amika', '--chat', '--data-dir', str(tmp_path / 'data'),
         '--smoke-test', '100'], cwd=Path(__file__).resolve().parents[1],
        env={**os.environ, 'QT_QPA_PLATFORM': 'offscreen'},
        capture_output=True, text=True, timeout=10,
    )
    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout.strip())
    assert report['gui_started'] and report['owned_chat_workers_stopped']
    assert report['startup_window'] == 'chat' and report['setup_visible'] is False
    pacing = report['scene_pacing']
    assert pacing['painted_frames'] == pacing['sampled_content_changes'] == 0
    assert pacing['fps'] is None and pacing['interval_p95_ms'] is None
    assert not report['migration_complete']
    assert str(tmp_path) not in result.stdout + result.stderr
    assert not (tmp_path / 'data/settings.json').exists()


def test_closing_camera_monitor_keeps_launched_chat_event_loop_running(tmp_path):
    from amika.core.paths import AppPaths
    from amika.settings.service import SettingsService

    settings = SettingsService(AppPaths(tmp_path).ensure())
    document = settings.save_form('chat', {
        'profiles': {'fixture': {'adapter': 'openaiCompatible', 'baseUrl': 'https://fixture.invalid/v1',
                                 'flags': {'supportsImages': True}}},
        'slots': {'llm': {'profile': 'fixture', 'model': 'fixture'}},
    }, 0)
    document = settings.save_form('vision', {
        'preferences': {'visionEnabled': True},
        'slots': {'vision': {'profile': 'fixture', 'model': 'fixture'}},
    }, document['version'])
    settings.save_form('privacy', {'preferences': {'cameraCaptureAllowed': True}}, document['version'])

    script = """
import json
import sys
from PySide6.QtCore import QTimer
from amika.__main__ import main
from amika.desktop import shortcuts
from amika.ui import setup_window

shortcuts.register_desktop_shortcuts = lambda *args, **kwargs: None
observed = {}

class ObservedSetup(setup_window.SetupWindow):
    def open_from_launcher(self):
        self.launch_window_ready.connect(lambda _: QTimer.singleShot(0, self.choose_camera))
        super().open_from_launcher()

    def choose_camera(self):
        self._open_chat_without_avatar()
        self.monitor = self.chat_window.vision.open()
        self.monitor.camera_inventory = lambda: (('Camera A', b'a'), ('Camera B', b'b'))
        self.monitor.refresh_cameras.click()
        self.wait_for_camera = QTimer(self)
        self.wait_for_camera.timeout.connect(self.close_monitor)
        self.wait_for_camera.start(10)

    def close_monitor(self):
        if self.monitor.inventory is not None:
            return
        self.wait_for_camera.stop()
        self.monitor.cameras.setCurrentIndex(1)
        observed['selected'] = self.monitor.selection('webcam') == b'b'
        self.monitor.close()
        QTimer.singleShot(50, self.type_in_chat)

    def type_in_chat(self):
        chat = self.chat_window
        chat.input.setPlainText('Another message')
        observed['chat_usable'] = chat.isVisible() and chat.send_button.isEnabled() and not self.isVisible()
        observed['monitor_closed'] = self.monitor.closed and not self.monitor.session.presence.active
        chat.close()

setup_window.SetupWindow = ObservedSetup
status = main(['--data-dir', sys.argv[1]])
print(json.dumps(observed))
raise SystemExit(status)
"""
    result = subprocess.run(
        [sys.executable, '-B', '-c', script, str(tmp_path)], cwd=Path(__file__).resolve().parents[1],
        env={**os.environ, 'QT_QPA_PLATFORM': 'offscreen'}, capture_output=True, text=True, timeout=15,
    )
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == {'selected': True, 'chat_usable': True, 'monitor_closed': True}


@pytest.mark.parametrize('surface', ['setup', 'chat', 'fallback'])
def test_smoke_waits_for_the_first_visible_surface(tmp_path, surface):
    script = """
import sys
from types import SimpleNamespace

from PySide6.QtCore import QTimer, Qt, Signal
from PySide6.QtGui import QColor, QImage
from PySide6.QtWidgets import QWidget
from amika.__main__ import main
from amika.ui import setup_window
from amika.ui.companion_scene import CompanionScene

surface, data = sys.argv[1:]

class Setup(QWidget):
    launch_window_ready = Signal(object)

    def __init__(self, paths):
        super().__init__()
        self.chat_window = QWidget(self, Qt.WindowType.Window) if surface != 'setup' else None
        if surface == 'chat':
            self.chat_window.scene = CompanionScene(paths, self.chat_window)
        if surface == 'fallback':
            self.avatar_session = object()
            self.chat_window.scene_binding = SimpleNamespace(session=None)

    def open_from_launcher(self):
        assert not self.isVisible()
        QTimer.singleShot(250, self.show_first_window)

    def show_first_window(self):
        visible = self if self.chat_window is None else self.chat_window
        visible.show()
        self.launch_window_ready.emit(visible)
        if surface == 'chat':
            for color in ('red', 'blue'):
                frame = QImage(64, 64, QImage.Format.Format_RGBA8888)
                frame.fill(QColor(color))
                visible.scene.set_avatar_frame(frame)
                visible.scene.grab()

    def shutdown_avatar_loading(self):
        if self.chat_window is not None:
            if surface == 'chat':
                assert self.chat_window.scene.shutdown()
            self.chat_window.close()
        return True

setup_window.SetupWindow = Setup
raise SystemExit(main(['--data-dir', data, '--smoke-test', '100']))
"""
    result = subprocess.run(
        [sys.executable, '-B', '-c', script, surface, str(tmp_path / 'data')],
        cwd=Path(__file__).resolve().parents[1],
        env={**os.environ, 'QT_QPA_PLATFORM': 'offscreen'},
        capture_output=True, text=True, timeout=10,
    )
    assert result.returncode == 0, result.stderr or result.stdout
    report = json.loads(result.stdout.strip())
    assert report['gui_started'] and report['owned_avatar_workers_stopped']
    assert report['startup_window'] == ('setup' if surface == 'setup' else 'chat')
    assert report['setup_visible'] is (surface == 'setup')
    if surface == 'chat':
        assert report['scene_pacing']['painted_frames'] == 2
        assert report['scene_pacing']['sampled_content_changes'] == 1


def test_direct_chat_tray_exit_runs_launcher_shutdown(tmp_path):
    script = """
import json
from pathlib import Path
import sys

from PySide6.QtCore import QTimer
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QSystemTrayIcon
from amika.__main__ import main
from amika.ui import chat_window

QSystemTrayIcon.isSystemTrayAvailable = lambda: True
observed = {}

class ObservedChat(chat_window.ChatWindow):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        QTimer.singleShot(0, self.trigger_exit)

    def trigger_exit(self):
        observed['requested'] = self.tray.isVisible() and self.isVisible()
        icons = Path(chat_window.__file__).with_name('icons')
        for name, size, icon in (('icon.png', 256, self.windowIcon()), ('tray-icon.png', 32, self.tray.icon())):
            expected = QIcon(str(icons / name)).pixmap(size, size)
            observed[name] = not expected.isNull() and icon.pixmap(size, size).toImage() == expected.toImage()
        assert self.tray.startup_action is None
        self.tray.exit_action.trigger()

    def shutdown(self, *args, **kwargs):
        clean = super().shutdown(*args, **kwargs)
        observed['clean'] = clean and not self._worker._thread.is_alive() and not self.tray.isVisible()
        return clean

chat_window.ChatWindow = ObservedChat
status = main(['--chat', '--data-dir', sys.argv[1]])
print(json.dumps(observed))
raise SystemExit(status)
"""
    result = subprocess.run(
        [sys.executable, '-B', '-c', script, str(tmp_path / 'data')],
        cwd=Path(__file__).resolve().parents[1],
        env={**os.environ, 'QT_QPA_PLATFORM': 'offscreen'},
        capture_output=True, text=True, timeout=15,
    )
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout.strip()) == {
        'requested': True, 'clean': True, 'icon.png': True, 'tray-icon.png': True,
    }
    assert not (tmp_path / 'data/settings.json').exists()


@pytest.mark.parametrize('mode', ['frozen', 'explicit', 'source', 'after-update', 'after-component-setup'])
def test_startup_toggle_is_only_admitted_by_the_normal_frozen_launcher(tmp_path, mode):
    script = """
import json
import sys

from PySide6.QtCore import QTimer, Signal
from PySide6.QtWidgets import QApplication, QWidget
from amika.__main__ import main
from amika.desktop import windows_startup, windowed
from amika.setup import installer_handoff
from amika.ui import setup_window
from amika.updates import launcher

admitted = []
helpers = []

class Setup(QWidget):
    launch_window_ready = Signal(object)

    def __init__(self, paths, *, windows_startup=None):
        super().__init__()
        self.paths = paths
        admitted.append(windows_startup is not None)

    def open_from_launcher(self):
        self.show()
        self.launch_window_ready.emit(self)
        admitted.append(getattr(QApplication.instance(), 'amika_updates', None) is not None)
        QTimer.singleShot(0, QApplication.quit)

    def shutdown_avatar_loading(self):
        return True

setup_window.SetupWindow = Setup
windows_startup.WindowsStartup = lambda executable: object()
windowed.show_startup_error = lambda: None
launcher.start_helper = lambda root, channel: helpers.append(channel)
installer_handoff.read_installer_handoff = lambda root: None
mode, data = sys.argv[1:]
sys.frozen = mode != 'source'
args = ['--' + mode] if mode.startswith('after-') else []
assert main(['--data-dir', data] if mode == 'explicit' else args) == 0
assert getattr(QApplication.instance(), 'amika_updates', None) is None
print(json.dumps([admitted, helpers]))
"""
    result = subprocess.run(
        [sys.executable, '-B', '-c', script, mode, str(tmp_path / 'explicit-data')],
        cwd=Path(__file__).resolve().parents[1],
        env={**os.environ, "QT_QPA_PLATFORM": "offscreen", "LOCALAPPDATA": str(tmp_path)},
        capture_output=True, text=True, timeout=15,
    )
    assert result.returncode == 0, result.stderr
    packaged = mode not in ('explicit', 'source') and sys.platform == 'win32'
    assert json.loads(result.stdout) == [[packaged, packaged], ['prototype'] if packaged else []]


@pytest.mark.parametrize('error, code', [
    (None, 0), ('foreign', 0), ('registry', 1),
])
def test_uninstaller_only_requests_removal_of_the_matching_entry(monkeypatch, error, code):
    from amika.__main__ import main
    from amika.desktop import windows_startup

    requests = []

    class Startup:
        def set_registered(self, enabled):
            requests.append(enabled)
            if error == 'foreign':
                raise windows_startup.StartupConflict
            if error == 'registry':
                raise PermissionError
            return False

    monkeypatch.setattr(windows_startup, 'frozen_windows_startup', Startup)
    with pytest.raises(SystemExit) as invalid:
        main(['--remove-windows-startup', '--data-dir', 'unrelated'])
    assert invalid.value.code == 2 and not requests
    assert main(['--remove-windows-startup']) == code
    assert requests == [False]
