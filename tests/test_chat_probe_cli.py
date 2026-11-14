"""Chat fixture dispatch requires explicit new storage and excludes other routes."""

import json
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

from amika import __main__ as launcher
from amika.conversation.probe import _selection


def test_chat_probe_dispatches_before_normal_setup_and_provider_state(monkeypatch, tmp_path, capsys):
    calls = []
    def run(data, report):
        calls.append((data, report))
        return {'valid': True, 'real_provider_contacted': False}
    monkeypatch.setitem(sys.modules, 'amika.conversation.probe', SimpleNamespace(run_chat_probe=run))
    monkeypatch.setattr(launcher, '_renderer_request', lambda *args: pytest.fail('Normal renderer startup'))
    data = tmp_path / '.local/chat'
    report = data / 'report.json'
    assert launcher.main(['--chat-probe', '--data-dir', str(data), '--report', str(report)]) == 0
    assert calls == [(data, report)]
    assert json.loads(capsys.readouterr().out)['real_provider_contacted'] is False


@pytest.mark.parametrize('extra', [['--doctor'], ['--smoke-test', '20'],
    ['--avatar', 'Witch.model3.json'], ['--frame-seed', '1'], ['--renderer', 'legacy'],
    ['--audio-playback-probe'], ['--screenshot', 'capture.png']])
def test_chat_probe_rejects_other_controls_before_any_fixture_start(extra, monkeypatch, tmp_path):
    monkeypatch.setitem(sys.modules, 'amika.conversation.probe',
        SimpleNamespace(run_chat_probe=lambda *args: pytest.fail('Fixture started')))
    with pytest.raises(SystemExit) as caught:
        launcher.main(['--chat-probe', '--data-dir', str(tmp_path / 'data'),
            '--report', str(tmp_path / 'data/report.json'), *extra])
    assert caught.value.code == 2


@pytest.mark.parametrize('flags', [[], ['--data-dir', 'data'], ['--report', 'report.json']])
def test_chat_probe_requires_both_explicit_paths(flags):
    with pytest.raises(SystemExit):
        launcher.main(['--chat-probe', *flags])


@pytest.mark.parametrize('data, report', [('existing', 'existing/report.json'),
    ('../escape', '../escape/report.json'), ('new', '../outside.json'), ('new', 'new/report.txt')])
def test_fixture_paths_reject_existing_state_and_escaping_reports(tmp_path, monkeypatch, data, report):
    monkeypatch.chdir(tmp_path)
    (tmp_path / '.local/existing').mkdir(parents=True)
    with pytest.raises(ValueError):
        _selection(Path('.local') / data, Path('.local') / report)
