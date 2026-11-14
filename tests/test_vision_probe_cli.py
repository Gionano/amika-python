"""Vision fixture dispatch cannot start real capture, another route or startup."""

import sys
from types import SimpleNamespace

import pytest

from amika import __main__ as launcher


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
