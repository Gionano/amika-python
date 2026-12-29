"""Windowed launcher behavior and privacy boundaries for unattended diagnostics."""

import json
from pathlib import Path
import sys
import threading
from types import SimpleNamespace

import pytest

from amika import __main__ as launcher, __version__
from amika.core.paths import AppPaths
from amika.desktop import diagnostics, windowed


def test_qt_and_worker_hooks_record_only_safe_locations_and_restore(tmp_path, monkeypatch):
    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QApplication

    monkeypatch.setenv('QT_QPA_PLATFORM', 'offscreen')
    app = QApplication.instance() or QApplication([])
    hooks = sys.excepthook, threading.excepthook, sys.unraisablehook
    paths = AppPaths(tmp_path / 'private-directory')
    log = paths.root / 'logs/crash.jsonl'

    def invalid_path():
        paths.child('../private-request')

    def fail():
        raise RuntimeError('private-response')

    with diagnostics.desktop_diagnostics(paths):
        assert not paths.root.exists()
        QTimer.singleShot(0, invalid_path)
        app.processEvents()
        thread = threading.Thread(target=fail, name='private-worker')
        thread.start()
        thread.join(timeout=3)
        assert not thread.is_alive()
        error = type('PrivateClass', (Exception,), {})('private-message')
        sys.unraisablehook(SimpleNamespace(exc_type=type(error), exc_traceback=None, exc_value=error))
        for _ in range(150):
            sys.excepthook(RuntimeError, RuntimeError('private-prompt'), None)
    assert hooks == (sys.excepthook, threading.excepthook, sys.unraisablehook)
    text = log.read_text('ascii')
    assert 'private' not in text.casefold() and str(tmp_path) not in text
    records = [json.loads(line) for line in text.splitlines()]
    assert [(r['source'], r['exception']) for r in records] == [
        ('gui', 'ValueError'), ('thread', 'RuntimeError'),
        ('unraisable', 'Exception'), ('gui', 'RuntimeError')]
    assert records[0]['frames'][0].startswith('amika.core.paths:')
    assert all(r['version'] == __version__ and r['utc'] for r in records)
    assert not any(r['frames'] for r in records[1:])


def test_diagnostics_rotate_off_thread_and_skip_invalid_files(tmp_path, monkeypatch):
    paths = AppPaths(tmp_path).ensure()
    log = paths.child('logs/crash.jsonl')
    backup = paths.child('logs/crash.previous.jsonl')
    log.write_bytes(b'x' * diagnostics._LIMIT)
    backup.write_bytes(b'old')
    original = diagnostics._append
    writes = []

    def observe(*args):
        writes.append(threading.get_ident())
        original(*args)

    monkeypatch.setattr(diagnostics, '_append', observe)
    with diagnostics.desktop_diagnostics(paths):
        sys.excepthook(ValueError, ValueError('private'), None)
    assert len(writes) == 1 and writes[0] != threading.get_ident()
    assert backup.read_bytes() == b'x' * diagnostics._LIMIT
    assert json.loads(log.read_text('ascii'))['exception'] == 'ValueError'
    elsewhere = tmp_path / 'unrelated'
    elsewhere.hardlink_to(log)
    before = elsewhere.read_bytes()
    with diagnostics.desktop_diagnostics(paths):
        sys.excepthook(OSError, OSError('private'), None)
    assert elsewhere.read_bytes() == before


def test_unavailable_diagnostics_folder_does_not_hide_original_failure(tmp_path):
    (tmp_path / 'logs').write_bytes(b'occupied')
    with pytest.raises(RuntimeError, match='fixture'):
        with diagnostics.desktop_diagnostics(AppPaths(tmp_path)):
            raise RuntimeError('fixture')
    assert (tmp_path / 'logs').read_bytes() == b'occupied'


@pytest.mark.parametrize('prototype', [True, False])
def test_frozen_gui_failures_are_local_and_safe(tmp_path, monkeypatch, prototype, capsys):
    paths = AppPaths(tmp_path / 'synthetic')
    report = tmp_path / 'result.json'
    monkeypatch.setattr(sys, 'frozen', True, raising=False)
    monkeypatch.setattr(launcher, '_launcher_paths', lambda *a, **k: paths)
    monkeypatch.setattr(windowed, 'show_startup_error', lambda: pytest.fail('Unexpected dialog'))
    identities = []
    monkeypatch.setattr(windowed, 'set_taskbar_identity', lambda *, prototype: identities.append(prototype))

    def fail(*args):
        raise RuntimeError('private-input')

    monkeypatch.setattr(launcher, '_run_gui', fail)
    assert launcher.main(['--smoke-test', '500', '--report', str(report), '--data-dir', str(paths.root)],
                         prototype=prototype) == 1
    assert identities == [prototype]
    assert json.loads(report.read_text('utf8'))['code'] == 'GUI_FAILED'
    record = json.loads(paths.child('logs/crash.jsonl').read_text('ascii'))
    assert record['exception'] == 'RuntimeError' and record['source'] == 'launcher'
    assert record['frames'][0].startswith('amika.__main__:')
    assert 'private-input' not in repr(record) + repr(capsys.readouterr())


def test_windowed_streams_preserve_existing_redirection(monkeypatch):
    stdout = sys.stdout
    with monkeypatch.context() as mp:
        mp.setattr(sys, 'stderr', None)
        windowed.ensure_streams()
        sink = sys.stderr
        try:
            sink.write('synthetic')
            sink.flush()
            windowed.ensure_streams()
            assert sys.stdout is stdout and sys.stderr is sink
        finally:
            sink.close()


def test_shortcuts_share_frozen_taskbar_ids(monkeypatch):
    installer = Path(__file__).resolve().parents[1] / 'packaging/amika.iss'
    contents = installer.read_text(encoding='utf8')
    assert contents.count('AppUserModelID: "{#AmikaTaskbarId}"') == 2
    identities = []

    def register(value):
        identities.append(value)

    shell = SimpleNamespace(SetCurrentProcessExplicitAppUserModelID=register)
    monkeypatch.setattr(windowed.ctypes, 'OleDLL', lambda _: shell, raising=False)
    monkeypatch.setattr(sys, 'platform', 'win32')
    monkeypatch.setattr(sys, 'frozen', True, raising=False)
    for prototype in (True, False):
        windowed.set_taskbar_identity(prototype=prototype)
    assert identities == ['Amika.Desktop.Prototype', 'Amika.Desktop']
    for identity in identities:
        assert f'#define AmikaTaskbarId "{identity}"' in contents
