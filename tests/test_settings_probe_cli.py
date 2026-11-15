"""Settings fixtures own startup and never enter normal provider/device routes."""

import json
import sys
from types import SimpleNamespace

import pytest

from amika import __main__ as launcher


def test_settings_probe_dispatches_before_normal_startup(monkeypatch, tmp_path, capsys):
    calls = []

    def run(data, report):
        calls.append((data, report))
        return {'valid': True, 'real_provider_contacted': False}

    monkeypatch.setitem(sys.modules, 'amika.settings.probe',
                        SimpleNamespace(run_settings_probe=run))
    monkeypatch.setattr(launcher, '_renderer_request',
                        lambda *args: pytest.fail('Normal startup entered'))
    data = tmp_path / 'data'
    report = data / 'report.json'
    assert launcher.main(['--settings-probe', '--data-dir', str(data),
                          '--report', str(report)]) == 0
    assert calls == [(data, report)]
    assert not json.loads(capsys.readouterr().out)['real_provider_contacted']


@pytest.mark.parametrize('extra', [[], ['--data-dir', 'data'], ['--report', 'report.json'],
    ['--data-dir', 'data', '--report', 'report.json', '--chat'],
    ['--data-dir', 'data', '--report', 'report.json', '--pap-probe'],
    ['--data-dir', 'data', '--report', 'report.json', '--smoke-test', '20']])
def test_settings_probe_rejects_missing_paths_and_other_routes(extra, monkeypatch):
    monkeypatch.setitem(sys.modules, 'amika.settings.probe', SimpleNamespace(
        run_settings_probe=lambda *args: pytest.fail('Fixture started')))
    with pytest.raises(SystemExit) as caught:
        launcher.main(['--settings-probe', *extra])
    assert caught.value.code == 2


@pytest.mark.parametrize('args', [[], ['--data-dir', 'data', '--avatar', 'avatar.json'],
                                 ['--data-dir', 'data', '--doctor']])
def test_direct_chat_requires_selected_data_and_exclusive_route(args):
    with pytest.raises(SystemExit) as caught:
        launcher.main(['--chat', *args])
    assert caught.value.code == 2
