"""Engine fixtures dispatch before normal startup and own their diagnostic route."""

import sys
from types import SimpleNamespace

import pytest

from amika import __main__ as launcher


def test_engine_probe_dispatches_without_normal_startup(monkeypatch, tmp_path):
    calls = []
    def run(data, report):
        calls.append((data, report))
        return {'valid': True, 'real_optional_download_verified': False}
    monkeypatch.setitem(sys.modules, 'amika.setup.engine_probe',
                        SimpleNamespace(run_engine_probe=run))
    monkeypatch.setattr(launcher, '_renderer_request',
                        lambda *args: pytest.fail('Normal startup entered'))
    data, report = tmp_path / 'data', tmp_path / 'data/report.json'
    assert launcher.main(['--engine-probe', '--data-dir', str(data), '--report', str(report)]) == 0
    assert calls == [(data, report)]


def test_failed_independent_proof_exits_before_startup(monkeypatch, tmp_path):
    monkeypatch.setitem(sys.modules, 'amika.setup.engine_probe', SimpleNamespace(
        run_engine_probe=lambda *args: {'valid': False, 'checks': {
            'seven_rewritten_receipt_rejected_by_source': False},
            'seven_provenance_fixture': True, 'real_extractor_executed': False}))
    monkeypatch.setattr(launcher, '_renderer_request',
                        lambda *args: pytest.fail('Normal startup entered after failed proof'))
    data = tmp_path / 'proof'
    assert launcher.main(['--engine-probe', '--data-dir', str(data),
                          '--report', str(data / 'report.json')]) == 1


def test_failed_native_restart_probe_cannot_enter_startup(monkeypatch, tmp_path):
    monkeypatch.setitem(sys.modules, 'amika.setup.engine_probe', SimpleNamespace(
        run_engine_probe=lambda *args: {'valid': False, 'checks': {
            'restart_pending_digest_preserved': False}, 'restart_gui_recovery_fixture': True,
            'real_process_death_verified': False}))
    monkeypatch.setattr(launcher, '_renderer_request',
                        lambda *args: pytest.fail('Startup after failed restart probe'))
    data = tmp_path / 'restart'
    assert launcher.main(['--engine-probe', '--data-dir', str(data),
                          '--report', str(data / 'report.json')]) == 1


def test_failed_semantic_catalog_cannot_enter_startup(monkeypatch, tmp_path):
    monkeypatch.setitem(sys.modules, 'amika.setup.engine_probe', SimpleNamespace(
        run_engine_probe=lambda *args: {'valid': False, 'checks': {
            'semantic_outer_and_payload_hash_tampering_rejected': False},
            'semantic_catalog_metadata_only': True, 'optional_environment_bootstrap_verified': False}))
    monkeypatch.setattr(launcher, '_renderer_request',
                        lambda *args: pytest.fail('Startup after failed semantic catalog probe'))
    data = tmp_path / 'semantic'
    assert launcher.main(['--engine-probe', '--data-dir', str(data),
                          '--report', str(data / 'report.json')]) == 1


@pytest.mark.parametrize('extra', [[], ['--data-dir', 'data'], ['--report', 'report.json'],
    ['--data-dir', 'data', '--report', 'report.json', '--chat'],
    ['--data-dir', 'data', '--report', 'report.json', '--settings-probe'],
    ['--data-dir', 'data', '--report', 'report.json', '--pap-probe'],
    ['--data-dir', 'data', '--report', 'report.json', '--doctor']])
def test_engine_probe_rejects_missing_paths_and_other_routes(extra, monkeypatch):
    monkeypatch.setitem(sys.modules, 'amika.setup.engine_probe', SimpleNamespace(
        run_engine_probe=lambda *args: pytest.fail('Fixture started')))
    with pytest.raises(SystemExit) as caught:
        launcher.main(['--engine-probe', *extra])
    assert caught.value.code == 2
