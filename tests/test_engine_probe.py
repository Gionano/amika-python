"""The engine diagnostic remains fixture-only and requires fresh local storage."""

import json
import os
import subprocess
from types import SimpleNamespace

import httpx
import pytest

from amika.setup.engine_probe import _run_data_projection, _run_semantic_catalog, _run_seven_proof, run_engine_probe
from amika.setup import engine_probe
from amika.setup.engine_store import EngineInstallError
from test_engine_resources import worker

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')


def test_native_engine_probe_uses_only_explicit_fixtures(tmp_path, monkeypatch):
    original = httpx.Client

    def fixture_client(*args, **kwargs):
        assert isinstance(kwargs.get('transport'), httpx.MockTransport)
        assert kwargs.get('trust_env') is False
        return original(*args, **kwargs)

    monkeypatch.setattr(httpx, 'Client', fixture_client)
    monkeypatch.setattr(subprocess, 'Popen', lambda *args, **kwargs: pytest.fail('Process launch in probe'))
    monkeypatch.setattr('amika.setup.engine_process.start_owned_process',
                        lambda *args, **kwargs: pytest.fail('Native process launch in probe'))
    monkeypatch.setattr('amika.setup.engine_hardware.probe_hardware',
                        lambda *args, **kwargs: pytest.fail('Live hardware probe'))
    monkeypatch.setattr('amika.setup.engine_install._disk_free',
                        lambda *_: pytest.fail('Live disk check in synthetic install'))
    monkeypatch.setattr('packaging.markers.default_environment',
                        lambda: pytest.fail('Ambient marker environment queried'))
    data = tmp_path / 'engine-first'
    result = run_engine_probe(data, data / 'report.json')
    assert result['valid'], result
    assert len(result['checks']) == 44 and all(result['checks'].values())
    assert result['seven_provenance_fixture'] and not result['real_extractor_executed']
    assert result['restart_gui_recovery_fixture'] and not result['real_process_death_verified']
    assert result['restart_selected_metadata_only']
    assert result['semantic_catalog_metadata_only']
    assert result['data_wheel_and_runtime_projection_fixture']
    assert all(value for name, value in result['checks'].items() if name.startswith('data_'))
    assert not result['optional_environment_bootstrap_verified']
    assert all(value for name, value in result['checks'].items() if name.startswith('restart_'))
    assert not result['real_endpoint_contacted'] and not result['optional_model_installed']
    assert not result['engine_startup_verified'] and not result['release_accepted']
    assert result == json.loads((data / 'report.json').read_text(encoding='utf-8'))
    second = tmp_path / 'engine-second'
    assert result == run_engine_probe(second, second / 'report.json')


def test_independent_seven_source_proof_has_no_real_extractor(tmp_path, monkeypatch):
    monkeypatch.setattr('amika.setup.engine_process.start_owned_process',
                        lambda *args, **kwargs: pytest.fail('Native extractor launch in fixture'))
    threads, clients, streams = [], [], []
    checks = _run_seven_proof(tmp_path / 'independent-seven', threads, clients, streams)
    assert len(checks) == 6 and all(checks.values()), checks
    assert threads and all(client.is_closed for client in clients)
    assert streams and all(stream.closed for stream in streams)


def test_semantic_catalog_proves_inert_wheels_without_bootstrap(tmp_path, monkeypatch):
    monkeypatch.setattr('amika.setup.engine_process.start_owned_process',
                        lambda *args, **kwargs: pytest.fail('Optional interpreter launch'))
    monkeypatch.setattr('amika.setup.engine_download.EngineDownloader.download',
                        lambda *args, **kwargs: pytest.fail('Optional catalog download'))
    monkeypatch.setattr('packaging.markers.default_environment',
                        lambda: pytest.fail('Ambient marker environment queried'))
    threads = []
    checks = worker(_run_semantic_catalog, tmp_path / 'semantic-catalog', threads)
    assert len(checks) == 7 and all(checks.values()), checks
    assert threads


def test_data_projection_admits_only_inert_bytes_without_optional_execution(tmp_path, monkeypatch):
    monkeypatch.setattr('amika.setup.engine_process.start_owned_process',
                        lambda *args, **kwargs: pytest.fail('Optional interpreter launch'))
    monkeypatch.setattr('amika.setup.engine_download.EngineDownloader.download',
                        lambda *args, **kwargs: pytest.fail('Optional catalog download'))
    threads = []
    checks = worker(_run_data_projection, tmp_path / 'data-projection', threads)
    assert len(checks) == 7 and all(checks.values()), checks
    assert threads and not (tmp_path / 'data-projection/stage').exists()


@pytest.mark.parametrize('releases', [True, False])
def test_data_fixture_cleanup_retries_same_owner_and_retains_permanent_refusal(monkeypatch, releases):
    clock, calls, sleeps = [0.0], [], []

    def sleep(seconds):
        sleeps.append(seconds)
        clock[0] += seconds

    def retry():
        calls.append(owner)
        return releases and len(calls) == 3

    owner = SimpleNamespace(retry_cleanup=retry)
    monkeypatch.setattr(engine_probe, 'time', SimpleNamespace(monotonic=lambda: clock[0], sleep=sleep))
    if releases:
        engine_probe._cleanup_data_fixture(owner)
        assert len(calls) == 3 and sleeps == [.01, .01]
    else:
        with pytest.raises(EngineInstallError) as failed:
            engine_probe._cleanup_data_fixture(owner)
        assert failed.value.code == 'data_fixture_cleanup'
        assert failed.value.retained_owners == (owner,)
        assert clock[0] == 10 and all(0 < value <= .01 for value in sleeps)
    assert all(value is owner for value in calls)


@pytest.mark.parametrize('kind', ['existing', 'outside_report', 'wrong_suffix', 'traversal'])
def test_probe_rejects_nonfresh_or_unbounded_selection(tmp_path, kind):
    data = tmp_path / 'fresh'
    report = data / 'report.json'
    if kind == 'existing':
        data.mkdir()
    elif kind == 'outside_report':
        report = tmp_path / 'elsewhere.json'
    elif kind == 'wrong_suffix':
        report = data / 'report.txt'
    else:
        data = tmp_path / '..' / 'parent-traversal'
        report = data / 'report.json'
    with pytest.raises(ValueError):
        run_engine_probe(data, report)
    assert not report.exists()
