"""Native memory fixture uses isolated paths and excludes private report data."""

import json
import gc
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import get_ident
import weakref

import pytest

from amika.memory import probe


def test_native_memory_probe_uses_live_receipts_and_closes_all_owned_work(tmp_path, monkeypatch):
    from shiboken6 import isValid

    gui_thread, destroyed, references = get_ident(), [], []
    original_window, original_player = probe.ChatWindow, probe.WasapiPcmPlayer

    class Window(original_window):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            references.append(weakref.ref(self))
            self.destroyed.connect(lambda *_: destroyed.append(('window', get_ident())))

    class Player(original_player):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            references.append(weakref.ref(self))
            self.destroyed.connect(lambda *_: destroyed.append(('player', get_ident())))

    monkeypatch.setattr(probe, 'ChatWindow', Window)
    monkeypatch.setattr(probe, 'WasapiPcmPlayer', Player)
    data = tmp_path / 'fixture'
    report = data / 'report.json'
    result = probe.run_memory_probe(data, report)
    assert result['valid'], result
    assert len(result['checks']) == 20 and all(result['checks'].values())
    assert result['owned_workers_stopped'] and result['native_windows_closed']
    assert result['native_roots_disposed']
    assert result['provider_fixture'] and result['device_fixture']
    assert not result['real_provider_contacted'] and not result['physical_audio_verified']
    assert not result['managed_embedding_verified'] and not result['full_feature_parity']
    assert not result['release_accepted']
    expected = {'writer_requests': 4, 'query_embedding_requests': 4,
        'document_embedding_requests': 7, 'reply_stage_requests': 18,
        'speech_requests': 9, 'playback_sessions': 9}
    assert {key: result[key] for key in expected} == expected
    encoded = report.read_text(encoding='utf-8')
    assert json.loads(encoded) == result
    for value in ('Hikari', 'Rina', probe._USER, probe._REACTION, 'provider.test', '127.0.0.1',
                  'private fixture', 'Legacy fixture', 'speakers', 'userText', 'assistantText'):
        assert value not in encoded
    assert len(destroyed) == 8
    assert sum(name == 'window' for name, _ in destroyed) == 4
    assert sum(name == 'player' for name, _ in destroyed) == 4
    assert all(thread == gui_thread for _, thread in destroyed)
    assert all(reference() is None or not isValid(reference()) for reference in references)
    with ThreadPoolExecutor(max_workers=1) as executor:
        assert executor.submit(get_ident).result(2) != gui_thread
        executor.submit(gc.collect).result(5)
    assert len(destroyed) == 8 and all(thread == gui_thread for _, thread in destroyed)


@pytest.mark.parametrize('choice', ('outside', 'report_escape', 'traversal', 'suffix'))
def test_invalid_memory_probe_paths_fail_before_native_gui_initialization(tmp_path, monkeypatch, choice):
    data = tmp_path / 'fixture'
    report = data / 'report.json'
    if choice == 'outside':
        data, report = Path.cwd() / 'outside-data', Path.cwd() / 'outside-data/report.json'
    elif choice == 'report_escape':
        report = tmp_path / 'report.json'
    elif choice == 'traversal':
        data, report = tmp_path / '..' / 'fixture', tmp_path / '..' / 'fixture/report.json'
    else:
        report = data / 'report.txt'

    def refused(*args, **kwargs):
        raise AssertionError('Native GUI must not initialize for invalid storage.')
    monkeypatch.setattr(probe, 'QApplication', refused)
    with pytest.raises(ValueError):
        probe.run_memory_probe(data, report)


def test_reused_memory_probe_data_is_never_opened(tmp_path, monkeypatch):
    data = tmp_path / 'fixture'
    data.mkdir()
    marker = data / 'preserved.txt'
    marker.write_bytes(b'explicit existing fixture')
    monkeypatch.setattr(probe, 'QApplication', lambda *args: pytest.fail('Existing data must stay closed.'))
    with pytest.raises(ValueError):
        probe.run_memory_probe(data, data / 'report.json')
    assert marker.read_bytes() == b'explicit existing fixture'
    assert not (data / 'report.json').exists()


def test_partial_probe_failure_returns_fixed_code_and_still_closes_started_owners(tmp_path, monkeypatch):
    original = probe.ChatWindow

    class FailedWindow(original):
        def send(self):
            accepted = super().send()
            if accepted:
                raise RuntimeError('private-vendor-secret')
            return accepted
    monkeypatch.setattr(probe, 'ChatWindow', FailedWindow)
    data = tmp_path / 'failure'
    result = probe.run_memory_probe(data, data / 'report.json')
    assert not result['valid'] and result['code'] == 'memory_fixture_failed'
    assert result['owned_workers_stopped'] and result['native_windows_closed']
    assert result['native_roots_disposed']
    assert result['checks']['all_native_memory_chat_provider_and_device_owners_closed']
    assert 'private-vendor-secret' not in (data / 'report.json').read_text()
