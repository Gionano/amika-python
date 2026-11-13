import json
import os
from pathlib import Path
import subprocess
import sys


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
