"""Native photo fixtures use fresh local storage and publish no private data."""

import json
from pathlib import Path

import pytest

from amika.pap import probe


def test_native_photo_probe_covers_owned_admission_planning_and_preview(tmp_path):
    data = tmp_path / 'fixture'
    report = data / 'report.json'
    result = probe.run_pap_probe(data, report)
    assert result['valid'], result
    assert len(result['checks']) == 21 and all(result['checks'].values())
    assert result['owned_workers_stopped']
    assert result['planner_requests'] == 3 and result['image_submissions'] == 3
    assert result['reference_uploads'] == 3 and result['image_downloads'] == 2
    assert not result['real_provider_contacted'] and not result['physical_image_generation_verified']
    assert not result['managed_engine_verified'] and not result['full_feature_parity']
    assert not result['release_accepted']
    encoded = report.read_text(encoding='utf-8')
    assert json.loads(encoded) == result
    for private in ('provider.test', '127.0.0.1', 'Fixture Witch', 'Fixture photo.',
                    'positive_prompt', 'Bearer', str(data), 'prompt_id', 'client_id'):
        assert private not in encoded


@pytest.mark.parametrize('choice', ('outside', 'traversal', 'report_escape', 'suffix'))
def test_invalid_native_photo_paths_fail_before_qt_or_selected_files(tmp_path, monkeypatch, choice):
    data, report = tmp_path / 'fixture', tmp_path / 'fixture/report.json'
    if choice == 'outside':
        data, report = Path.cwd() / 'outside-data', Path.cwd() / 'outside-data/report.json'
    elif choice == 'traversal':
        data, report = tmp_path / '..' / 'fixture', tmp_path / '..' / 'fixture/report.json'
    elif choice == 'report_escape':
        report = tmp_path / 'report.json'
    else:
        report = data / 'report.txt'
    monkeypatch.setattr(probe, 'QApplication', lambda *args: pytest.fail('Qt must stay closed.'))
    with pytest.raises(ValueError):
        probe.run_pap_probe(data, report)


def test_reused_native_photo_data_is_preserved(tmp_path, monkeypatch):
    data = tmp_path / 'fixture'
    data.mkdir()
    marker = data / 'preserved.txt'
    marker.write_bytes(b'explicit fixture')
    monkeypatch.setattr(probe, 'QApplication', lambda *args: pytest.fail('Qt must stay closed.'))
    with pytest.raises(ValueError):
        probe.run_pap_probe(data, data / 'report.json')
    assert marker.read_bytes() == b'explicit fixture'


def test_partial_native_photo_failure_keeps_fixed_code_and_cleans_started_owners(tmp_path, monkeypatch):
    original = probe.ChatWindow

    class FailedWindow(original):
        def send(self):
            accepted = super().send()
            if accepted:
                raise RuntimeError('private-vendor-secret')
            return accepted

    monkeypatch.setattr(probe, 'ChatWindow', FailedWindow)
    data = tmp_path / 'failed-fixture'
    result = probe.run_pap_probe(data, data / 'report.json')
    assert not result['valid'] and result['code'] == 'photo_fixture_failed'
    assert result['owned_workers_stopped']
    assert 'private-vendor-secret' not in (data / 'report.json').read_text()
