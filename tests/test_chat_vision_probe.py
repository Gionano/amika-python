"""Owning probe checks and explicit-path/private-output admission."""

import json
import os
from pathlib import Path

import pytest

from amika.vision import chat_probe


os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')


def test_native_chat_vision_fixture_closes_all_owners_without_claiming_devices(tmp_path):
    data, report = tmp_path / 'fixture', tmp_path / 'fixture/report.json'
    result = chat_probe.run_chat_vision_probe(data, report)
    assert result['valid'], result
    assert result['checks']['local_screen_stays_live_in_chat_after_monitor_close']
    assert all(result['checks'].values())
    assert result['vision_requests'] == 5 and result['router_requests'] == 1
    assert result['stage_requests'] == 10 and result['capture_sessions'] >= 8
    assert result['owned_workers_stopped'] and result['owned_capture_workers_stopped']
    assert result['owned_camera_inventory_workers_stopped'] and result['native_window_closed']
    assert result['provider_fixture'] and result['device_fixture']
    assert not result['real_provider_contacted'] and not result['physical_screen_verified']
    assert not result['physical_camera_verified'] and not result['physical_audio_verified']
    assert not result['full_conversation_parity'] and not result['release_accepted']
    encoded = report.read_text(encoding='utf-8')
    assert json.loads(encoded) == result
    assert not any(value in encoded for value in ('Fresh screen fixture error.',
        'Cached camera fixture', 'Inspect routed fixture.', 'Look at the screen.',
        'provider.test', 'private fixture provider failure', 'fixture-camera', 'data:image'))
    assert not data.joinpath('settings.json').exists() and not data.joinpath('secrets.dat').exists()


@pytest.mark.parametrize('selection', ['outside', 'existing', 'parent', 'suffix', 'escape'])
def test_probe_rejects_unselected_or_reused_storage_before_gui(monkeypatch, tmp_path, selection):
    data, report = tmp_path / 'new', tmp_path / 'new/report.json'
    if selection == 'outside':
        data, report = Path.cwd() / 'outside-chat-vision', Path.cwd() / 'outside-chat-vision/report.json'
    elif selection == 'existing':
        data.mkdir()
    elif selection == 'parent':
        report = tmp_path / 'report.json'
    elif selection == 'suffix':
        report = data / 'report.txt'
    else:
        data = data / '..' / 'escaped'
        report = data / 'report.json'
    monkeypatch.setattr(chat_probe, 'QApplication', lambda *args: pytest.fail('GUI opened'))
    with pytest.raises(ValueError):
        chat_probe.run_chat_vision_probe(data, report)


def test_probe_failure_report_is_sanitized_and_never_claims_completion(monkeypatch, tmp_path):
    def fail(*args, **kwargs):
        raise RuntimeError('private dialogue and configured credential')
    monkeypatch.setattr(chat_probe, 'ChatWindow', fail)
    data, report = tmp_path / 'failed-fixture', tmp_path / 'failed-fixture/report.json'
    result = chat_probe.run_chat_vision_probe(data, report)
    assert not result['valid'] and result['code'] == 'chat_vision_fixture_failed'
    assert not result['owned_workers_stopped'] and not result['native_window_closed']
    assert not result['real_provider_contacted'] and not result['release_accepted']
    assert 'private dialogue' not in report.read_text(encoding='utf-8')
    assert json.loads(report.read_text(encoding='utf-8')) == result


def test_probe_partial_failure_closes_started_owners_without_leaking_exception(monkeypatch, tmp_path):
    def fail(*args, **kwargs):
        raise RuntimeError('private discovery failure and configured credential')
    monkeypatch.setattr(chat_probe.VisionMonitor, '_cameras', fail)
    data = tmp_path / 'partial-fixture'
    report = data / 'report.json'
    result = chat_probe.run_chat_vision_probe(data, report)
    assert not result['valid'] and result['code'] == 'chat_vision_fixture_failed'
    assert result['vision_requests'] == 2 and result['stage_requests'] == 4
    assert result['owned_workers_stopped'] and result['owned_capture_workers_stopped']
    assert result['owned_camera_inventory_workers_stopped'] and result['native_window_closed']
    assert result['checks']['all_capture_provider_and_native_gui_owners_closed']
    assert not result['real_provider_contacted'] and not result['release_accepted']
    encoded = report.read_text(encoding='utf-8')
    assert 'private discovery failure' not in encoded and 'configured credential' not in encoded
    assert json.loads(encoded) == result
