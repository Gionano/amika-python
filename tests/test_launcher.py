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
    assert not report['migration_complete']
    assert str(tmp_path) not in result.stdout + result.stderr
    assert not (tmp_path / 'data/settings.json').exists()


def test_direct_chat_tray_exit_runs_launcher_shutdown(tmp_path):
    script = """
import json
import sys

from PySide6.QtCore import QTimer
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
    assert json.loads(result.stdout.strip()) == {'requested': True, 'clean': True}
    assert not (tmp_path / 'data/settings.json').exists()


@pytest.mark.parametrize('mode', ['frozen', 'explicit', 'source'])
def test_startup_toggle_is_only_admitted_by_the_normal_frozen_launcher(tmp_path, mode):
    script = """
import json
import sys

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication, QWidget
from amika.__main__ import main
from amika.desktop import windows_startup
from amika.ui import setup_window

admitted = []

class Setup(QWidget):
    def __init__(self, paths, *, windows_startup=None):
        super().__init__()
        admitted.append(windows_startup is not None)
        QTimer.singleShot(0, QApplication.quit)

    def shutdown_avatar_loading(self):
        return True

setup_window.SetupWindow = Setup
windows_startup.WindowsStartup = lambda executable: object()
mode, data = sys.argv[1:]
sys.frozen = mode != 'source'
assert main(['--data-dir', data] if mode == 'explicit' else []) == 0
assert len(admitted) == 1
print(json.dumps(admitted[0]))
"""
    result = subprocess.run(
        [sys.executable, '-B', '-c', script, mode, str(tmp_path / 'explicit-data')],
        cwd=Path(__file__).resolve().parents[1],
        env={**os.environ, "QT_QPA_PLATFORM": "offscreen", "LOCALAPPDATA": str(tmp_path)},
        capture_output=True, text=True, timeout=15,
    )
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == (mode == 'frozen' and sys.platform == 'win32')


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
