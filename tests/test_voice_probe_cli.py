"""Voice fixtures require isolated storage and never dispatch normal startup."""

import sys
from types import SimpleNamespace

import pytest

from amika import __main__ as launcher


def test_voice_probe_dispatches_before_normal_setup(monkeypatch, tmp_path):
    calls = []
    def run(data, report):
        calls.append((data, report))
        return {'valid': True}
    monkeypatch.setitem(sys.modules, 'amika.conversation.voice_probe', SimpleNamespace(run_voice_probe=run))
    monkeypatch.setattr(launcher, '_renderer_request', lambda *args: pytest.fail('Normal startup'))
    data, report = tmp_path / 'data', tmp_path / 'data/report.json'
    assert launcher.main(['--voice-probe', '--data-dir', str(data), '--report', str(report)]) == 0
    assert calls == [(data, report)]


@pytest.mark.parametrize('extra', [['--chat-probe'], ['--doctor'], ['--audio-playback-probe'],
    ['--smoke-test', '20'], ['--avatar', 'Witch.model3.json'], ['--renderer', 'legacy']])
def test_voice_probe_rejects_other_controls(extra, monkeypatch, tmp_path):
    monkeypatch.setitem(sys.modules, 'amika.conversation.voice_probe',
        SimpleNamespace(run_voice_probe=lambda *args: pytest.fail('Fixture started')))
    with pytest.raises(SystemExit) as caught:
        launcher.main(['--voice-probe', '--data-dir', str(tmp_path / 'data'),
            '--report', str(tmp_path / 'data/report.json'), *extra])
    assert caught.value.code == 2


@pytest.mark.parametrize('extra', [[], ['--data-dir', 'data'], ['--report', 'report.json']])
def test_voice_probe_requires_both_paths(extra):
    with pytest.raises(SystemExit):
        launcher.main(['--voice-probe', *extra])
