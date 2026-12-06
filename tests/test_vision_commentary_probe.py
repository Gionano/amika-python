"""Native visual-reflection/commentary evidence, privacy and storage boundaries."""

import json
import os
from pathlib import Path

import pytest

from amika.vision import commentary_probe


os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')


def test_native_visual_reflection_commentary_fixture_closes_owners_and_keeps_evidence_private(tmp_path):
    data = tmp_path / 'fixture'
    report = data / 'report.json'
    result = commentary_probe.run_vision_commentary_probe(data, report)
    assert result['valid'], result
    assert len(result['checks']) == 24 and all(result['checks'].values())
    assert result['checks']['closing_last_monitor_preserves_inflight_visual_reflection']
    assert result['checks']['closing_last_monitor_preserves_capture_and_inflight_commentary']
    assert result['checks']['continuous_off_clears_passive_context_and_preserves_capture']
    assert result['checks']['continuous_off_cancels_visual_reflection_and_private_guidance']
    assert result['checks']['continuous_off_cancels_filter_without_late_speech_or_history']
    assert result['reflection_requests'] == 5 and result['filter_requests'] == 7
    assert result['speech_requests'] == 12 and result['playback_sessions'] == 12
    assert result['vision_requests'] == 15 and result['capture_sessions'] == 17
    assert result['owned_workers_stopped'] and result['native_window_closed']
    assert result['provider_fixture'] and result['device_fixture']
    assert not result['real_provider_contacted'] and not result['physical_screen_verified']
    assert not result['physical_camera_verified'] and not result['physical_audio_verified']
    assert not result['memory_evidence_verified'] and not result['full_feature_parity']
    assert not result['release_accepted']
    encoded = report.read_text(encoding='utf-8')
    assert json.loads(encoded) == result
    assert not any(value in encoded for value in (commentary_probe._COMMENT, commentary_probe._HINT,
        commentary_probe._SEED, 'provider.test', 'voice.test', 'fixture-camera', 'data:image'))
    assert not data.joinpath('settings.json').exists() and not data.joinpath('secrets.dat').exists()


@pytest.mark.parametrize('selection', ['outside', 'existing', 'parent', 'suffix', 'escape'])
def test_commentary_probe_rejects_unselected_storage_before_gui(monkeypatch, tmp_path, selection):
    data, report = tmp_path / 'new', tmp_path / 'new/report.json'
    if selection == 'outside':
        data, report = Path.cwd() / 'outside-commentary', Path.cwd() / 'outside-commentary/report.json'
    elif selection == 'existing':
        data.mkdir()
    elif selection == 'parent':
        report = tmp_path / 'report.json'
    elif selection == 'suffix':
        report = data / 'report.txt'
    else:
        data = data / '..' / 'escaped'
        report = data / 'report.json'
    monkeypatch.setattr(commentary_probe, 'QApplication', lambda *args: pytest.fail('GUI opened'))
    with pytest.raises(ValueError):
        commentary_probe.run_vision_commentary_probe(data, report)


def test_commentary_probe_failure_report_never_exposes_exception_or_claims_acceptance(monkeypatch, tmp_path):
    def fail(*args, **kwargs):
        raise RuntimeError('private commentary and configured credential')
    monkeypatch.setattr(commentary_probe, 'ChatWindow', fail)
    data = tmp_path / 'failed-fixture'
    report = data / 'report.json'
    result = commentary_probe.run_vision_commentary_probe(data, report)
    assert not result['valid'] and result['code'] == 'vision_commentary_fixture_failed'
    assert not result['native_window_closed'] and not result['release_accepted']
    assert not result['real_provider_contacted']
    encoded = report.read_text(encoding='utf-8')
    assert 'private commentary' not in encoded and 'configured credential' not in encoded
    assert json.loads(encoded) == result
