"""Vision fixture dispatch cannot start real capture, another route or startup."""

import json
import sys
from types import SimpleNamespace

import pytest

from amika import __main__ as launcher


def test_vision_probe_exercises_live_sources_without_a_monitor_or_provider(monkeypatch, tmp_path):
    monkeypatch.setenv('QT_QPA_PLATFORM', 'offscreen')
    data = tmp_path / 'vision-fixture'
    report = data / 'report.json'
    assert launcher.main(['--vision-probe', '--data-dir', str(data), '--report', str(report)]) == 0
    result = json.loads(report.read_bytes())
    assert result['valid'] and all(result['checks'].values())
    assert result['checks']['source_switches_wait_for_first_frames']
    assert result['checks']['capture_continues_without_a_monitor_or_provider']
    assert result['checks']['reopened_monitor_reuses_live_capture_and_previews']
    assert result['checks']['changed_scene_is_analyzed_while_monitor_closed']
    assert result['checks']['stopping_analysis_clears_context_and_keeps_local_sources_live']
    assert result['checks']['explicit_inspection_works_with_analysis_off_and_monitor_closed']
    assert result['vision_requests'] == 4 and result['owned_workers_stopped']
    assert result['device_fixture'] and not result['physical_camera_verified']
    assert not result['physical_screen_verified'] and not result['real_provider_contacted']


def test_vision_probe_dispatches_before_normal_startup(monkeypatch, tmp_path):
    calls = []
    def run(data, report):
        calls.append((data, report))
        return {'valid': True, 'physical_screen_verified': False, 'physical_camera_verified': False}
    monkeypatch.setitem(sys.modules, 'amika.vision.probe', SimpleNamespace(run_vision_probe=run))
    monkeypatch.setattr(launcher, '_renderer_request', lambda *args: pytest.fail('Normal startup'))
    data, report = tmp_path / 'data', tmp_path / 'data/report.json'
    assert launcher.main(['--vision-probe', '--data-dir', str(data), '--report', str(report)]) == 0
    assert calls == [(data, report)]


@pytest.mark.parametrize('extra', [['--hearing-probe'], ['--input-probe'], ['--automation-probe'],
    ['--voice-probe'], ['--chat-probe'], ['--doctor'], ['--audio-capture-probe'],
    ['--display-doctor'], ['--smoke-test', '20'], ['--avatar', 'Witch.model3.json']])
def test_vision_probe_rejects_other_routes(extra, monkeypatch, tmp_path):
    monkeypatch.setitem(sys.modules, 'amika.vision.probe',
        SimpleNamespace(run_vision_probe=lambda *args: pytest.fail('Fixture started')))
    with pytest.raises(SystemExit) as caught:
        launcher.main(['--vision-probe', '--data-dir', str(tmp_path / 'data'),
            '--report', str(tmp_path / 'data/report.json'), *extra])
    assert caught.value.code == 2


@pytest.mark.parametrize('flags', [[], ['--data-dir', 'data'], ['--report', 'report.json']])
def test_vision_probe_requires_explicit_paths(flags):
    with pytest.raises(SystemExit):
        launcher.main(['--vision-probe', *flags])
