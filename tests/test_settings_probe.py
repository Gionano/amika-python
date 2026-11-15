"""Actual native forms/DPAPI fixtures report deterministic, scoped evidence."""

import json
import gc
import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import get_ident
import weakref

import pytest

from amika.settings.probe import _CHECKS, _KEYS, _URLS, run_settings_probe


pytestmark = pytest.mark.skipif(os.name != 'nt', reason='CurrentUser DPAPI requires Windows.')


def test_native_settings_probe_real_persistence_and_reports_are_deterministic(tmp_path, monkeypatch):
    from amika.settings import probe
    from shiboken6 import isValid

    monkeypatch.chdir(tmp_path)
    gui_thread, destroyed, references = get_ident(), [], []
    original_setup, original_settings = probe.SetupWindow, probe.SettingsWindow

    class Setup(original_setup):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            references.append(weakref.ref(self))
            self.destroyed.connect(lambda *_: destroyed.append(get_ident()))

    class Settings(original_settings):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            references.append(weakref.ref(self))
            self.destroyed.connect(lambda *_: destroyed.append(get_ident()))

    monkeypatch.setattr(probe, 'SetupWindow', Setup)
    monkeypatch.setattr(probe, 'SettingsWindow', Settings)
    results = []
    for label in ('first', 'restarted'):
        data = Path('.local') / label
        report = data / 'report.json'
        result = run_settings_probe(data, report)
        assert result['valid'], result
        assert json.loads(report.read_text()) == result
        assert set(result['checks']) == set(_CHECKS)
        assert all(type(value) is bool and value for value in result['checks'].values())
        assert result['counts'] == {'windows': 3, 'workers': 6, 'requests': 4,
                                    'registries': 4, 'streams': 4}
        assert result['owned_workers_stopped'] and result['native_windows_closed']
        assert result['native_roots_disposed']
        assert result['provider_fixture'] and result['avatar_validation_fixture']
        for field in ('real_provider_contacted', 'physical_device_verified', 'avatar_rendering_verified',
                      'full_feature_parity', 'migration_accepted', 'release_accepted'):
            assert result[field] is False
        encoded = json.dumps(result)
        assert all(value not in encoded for value in (*_KEYS, *_URLS, str(data.absolute()), str(report.absolute())))
        settings = json.loads((data / 'settings.json').read_text())
        assert settings['ui']['language'] == 'en' and settings['preferences']['memoryEnabled']
        assert not settings['preferences']['cameraCaptureAllowed']
        assert not settings['preferences']['voiceEnabled'] and not settings['preferences']['papEnabled']
        assert not (data / 'private-selected-avatar.model3.json').exists()
        assert not (data / 'private-selected-card.json').exists()
        assert not (data / 'private-selected-reference.png').exists()
        envelope = json.loads((data / 'secrets.dat').read_text())
        assert envelope['backend'] == 'windows-dpapi'
        assert all(key not in json.dumps(settings) for key in _KEYS)
        results.append(result)
    assert results[0] == results[1]
    assert len(destroyed) == 6 and all(thread == gui_thread for thread in destroyed)
    assert all(reference() is None or not isValid(reference()) for reference in references)
    with ThreadPoolExecutor(max_workers=1) as executor:
        executor_thread = executor.submit(get_ident).result(2)
        assert executor_thread != gui_thread
        executor.submit(gc.collect).result(5)
    assert len(destroyed) == 6 and all(thread == gui_thread for thread in destroyed)


def test_failed_native_settings_probe_keeps_private_errors_out_and_closes_owners(tmp_path, monkeypatch):
    from amika.ui.setup_window import SetupWindow

    monkeypatch.chdir(tmp_path)
    def failed_test(self):
        raise RuntimeError(_KEYS[0] + ' ' + _URLS[0] + ' ' + str(tmp_path))
    monkeypatch.setattr(SetupWindow, '_test_provider', failed_test)
    report = Path('.local/failed/report.json')
    result = run_settings_probe(report.parent, report)
    assert not result['valid'] and result['code'] == 'settings_fixture_failed'
    assert result['failed_stage'] == 'required_chat'
    assert result['owned_workers_stopped'] and result['native_windows_closed']
    assert result['native_roots_disposed']
    assert set(result['checks']) == set(_CHECKS)
    assert all(type(value) is bool for value in result['checks'].values())
    assert result['counts']['requests'] == result['counts']['registries'] == 0
    encoded = report.read_text()
    assert all(value not in encoded for value in (*_KEYS, *_URLS, str(tmp_path)))
    assert json.loads(encoded) == result


def test_probe_retains_native_window_when_shutdown_proof_raises(tmp_path, monkeypatch):
    from amika.settings import probe
    from amika.ui.probe_cleanup import dispose_probe_roots, retained_probe_roots
    from shiboken6 import isValid

    monkeypatch.chdir(tmp_path)
    original = probe.SetupWindow
    gui_thread, references, destroyed = get_ident(), [], []

    class Unconfirmed(original):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            references.append(weakref.ref(self))
            self.destroyed.connect(lambda *_: destroyed.append(get_ident()))

        def shutdown_avatar_loading(self, timeout=3):
            assert super().shutdown_avatar_loading(timeout)
            raise RuntimeError('Unconfirmed fixture disposal')

    monkeypatch.setattr(probe, 'SetupWindow', Unconfirmed)
    report = Path('.local/unconfirmed/report.json')
    result = run_settings_probe(report.parent, report)
    roots = tuple(reference() for reference in references)
    try:
        assert not result['valid'] and not result['native_roots_disposed']
        assert len(roots) == 1 and isValid(roots[0]) and not destroyed
        assert any(roots[0] is owner for owner in retained_probe_roots())
        with ThreadPoolExecutor(max_workers=1) as executor:
            executor.submit(gc.collect).result(5)
        assert isValid(roots[0]) and not destroyed
        assert original.shutdown_avatar_loading(roots[0], 3)
        assert dispose_probe_roots(roots, cleanup_confirmed=True)
        assert destroyed == [gui_thread]
    finally:
        for root in roots:
            if isValid(root):
                original.shutdown_avatar_loading(root, 3)
        dispose_probe_roots(roots, cleanup_confirmed=True)


@pytest.mark.parametrize('kind', ('outside_data', 'outside_report', 'traversal', 'existing'))
def test_probe_path_admission_preserves_existing_files(tmp_path, monkeypatch, kind):
    monkeypatch.chdir(tmp_path)
    data, report = Path('.local/fresh'), Path('.local/fresh/report.json')
    if kind == 'outside_data':
        data, report = Path('outside'), Path('outside/report.json')
    elif kind == 'outside_report':
        report = Path('.local/other/report.json')
    elif kind == 'traversal':
        data, report = Path('.local/../outside'), Path('.local/../outside/report.json')
    else:
        data.mkdir(parents=True)
        report.write_text('preserved fixture')
    with pytest.raises(ValueError):
        run_settings_probe(data, report)
    if kind == 'existing':
        assert report.read_text() == 'preserved fixture'
        assert list(data.iterdir()) == [report]
    else:
        assert not data.exists() and not report.exists()


def test_unconfirmed_native_roots_stay_owned_until_gui_disposal_and_executor_gc():
    from PySide6.QtWidgets import QApplication, QWidget
    from shiboken6 import isValid
    from amika.audio.wasapi_player import WasapiPcmPlayer
    from amika.ui.probe_cleanup import dispose_probe_roots, retained_probe_roots

    app = QApplication.instance() or QApplication(['native-probe-cleanup-test'])
    gui_thread, destroyed = get_ident(), []
    window = QWidget()
    child = QWidget(window)
    player = WasapiPcmPlayer()
    for name, root in (('window', window), ('child', child), ('player', player)):
        root.destroyed.connect(lambda *_, label=name: destroyed.append((label, get_ident())))
    references = tuple(weakref.ref(root) for root in (window, player))
    assert not dispose_probe_roots((window, player), cleanup_confirmed=False, application=app)
    assert all(any(reference() is root for root in retained_probe_roots()) for reference in references)
    del window, child, player, root
    with ThreadPoolExecutor(max_workers=1) as executor:
        executor.submit(gc.collect).result(5)
        assert all(reference() is not None and isValid(reference()) for reference in references)
        with pytest.raises(RuntimeError, match='GUI thread'):
            executor.submit(dispose_probe_roots, tuple(reference() for reference in references),
                            cleanup_confirmed=True, application=app).result(2)
    assert not destroyed
    roots = tuple(reference() for reference in references)
    try:
        roots[0].close()
        assert roots[1].close(timeout=0)
        assert dispose_probe_roots(roots, cleanup_confirmed=True, application=app)
        assert {name for name, _ in destroyed} == {'window', 'child', 'player'}
        assert all(thread == gui_thread for _, thread in destroyed)
        assert all(not isValid(root) for root in roots)
        assert all(all(root is not owner for owner in retained_probe_roots()) for root in roots)
        with ThreadPoolExecutor(max_workers=1) as executor:
            executor.submit(gc.collect).result(5)
        assert len(destroyed) == 3 and all(thread == gui_thread for _, thread in destroyed)
    finally:
        dispose_probe_roots(roots, cleanup_confirmed=True, application=app)
