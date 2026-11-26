"""Standalone optional-service fixtures; no Torch, models, GPU, or downloads."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import replace
import hashlib
import http.client
import importlib.util
import json
import math
import os
from pathlib import Path
import queue
import socket
import subprocess
import sys
import threading
import time
from types import SimpleNamespace

import pytest

from amika.memory.embedding import service
from amika.memory.managed_embedding import ManagedLocalEmbedding
from amika.providers.errors import ProviderError
from amika.setup.engine_bge_launch import start_managed_bge
from amika.setup.engine_bootstrap import isolated_environment
from amika.setup.engine_process import ProcessCommand


REVISION = 'a' * 40
_ENVIRONMENT = ('HF_HUB_OFFLINE', 'TRANSFORMERS_OFFLINE', 'HF_HUB_DISABLE_TELEMETRY',
                'HF_HUB_DISABLE_IMPLICIT_TOKEN', 'TOKENIZERS_PARALLELISM', 'DO_NOT_TRACK',
                'HF_HOME', 'HF_HUB_CACHE', 'HF_ASSETS_CACHE', 'TRANSFORMERS_CACHE', 'HF_TOKEN_PATH',
                'TORCH_HOME', 'TORCH_EXTENSIONS_DIR', 'TORCHINDUCTOR_CACHE_DIR', 'CUDA_CACHE_PATH',
                'HF_TOKEN', 'HUGGING_FACE_HUB_TOKEN')


@pytest.fixture(autouse=True)
def restore_optional_environment(monkeypatch):
    for name in _ENVIRONMENT:
        monkeypatch.setenv(name, os.environ.get(name, ''))


def model_files():
    config = {**service._MODEL_CONFIG, 'architectures': ['XLMRobertaModel']}
    tokenizer = {'tokenizer_class': 'XLMRobertaTokenizer', 'model_max_length': 8192,
                 'bos_token': '<s>', 'eos_token': '</s>', 'unk_token': '<unk>',
                 'pad_token': '<pad>', 'mask_token': {'content': '<mask>'}}
    return {'config.json': json.dumps(config).encode(), 'tokenizer_config.json': json.dumps(tokenizer).encode(),
            'tokenizer.json': b'{"model":{"type":"Unigram","vocab":[]}}',
            'model.safetensors': b'synthetic non-model bytes, fake loader only'}


def selected_model(root, files=None, *, manifest_edit=None):
    folder = root / 'explicit-model'
    folder.mkdir()
    files = model_files() if files is None else files
    for name, data in files.items():
        (folder / name).write_bytes(data)
    manifest = {'schemaVersion': 1, 'model': service.MODEL_ID, 'tag': service.MODEL_TAG,
                'dimensions': 768, 'revision': REVISION,
                'files': [{'path': name, 'sizeBytes': len(data), 'sha256': hashlib.sha256(data).hexdigest()}
                          for name, data in sorted(files.items())]}
    if manifest_edit is not None:
        manifest_edit(manifest)
    data = json.dumps(manifest, sort_keys=True, separators=(',', ':')).encode()
    path = root / 'reviewed-model-manifest.json'
    path.write_bytes(data)
    return folder, path, hashlib.sha256(data).hexdigest()


def admission(root, files=None, **kwargs):
    folder, manifest, digest = selected_model(root, files, **kwargs)
    return service.admit_model(folder, manifest, digest, REVISION)


class FakeEncoder:
    model_id, tag, dimensions, revision = service.MODEL_ID, service.MODEL_TAG, 768, REVISION

    def __init__(self, folder=None, device='cpu'):
        self.device, self.calls = device, []
        self.entered, self.release = threading.Event(), threading.Event()
        self.hold = False
        self.closed = False
        self.result = None
        self.error = False
        self.close_allowed = True

    def encode(self, texts, task_type):
        self.calls.append((list(texts), task_type))
        self.entered.set()
        if self.hold:
            assert self.release.wait(3), 'fixture release timed out'
        if self.error:
            raise RuntimeError('private fixture text must never enter logs')
        return self.result if self.result is not None else [[2.] + [0.] * 1023 for _ in texts]

    def close(self):
        if not self.close_allowed:
            return False
        self.closed = True
        return True


def loaded(root):
    selected = admission(root)
    fake = FakeEncoder()
    encoder = service.load_encoder(selected.model_dir, 'cpu', admission=selected,
                                   factory=lambda *_: fake, cuda_available=False)
    return encoder, fake


@contextmanager
def serving(root, **kwargs):
    encoder, fake = loaded(root)
    server = service.make_server(encoder, port=0, **kwargs)
    thread = threading.Thread(target=lambda: server.serve_forever(poll_interval=.01), daemon=True)
    thread.start()
    try:
        yield server, encoder, fake
    finally:
        fake.release.set()
        server.shutdown()
        assert server.server_close()
        thread.join(1)
        assert not thread.is_alive() and encoder.closed


def request(server, method='GET', path='/health', body=None, headers=None):
    client = http.client.HTTPConnection('127.0.0.1', server.server_address[1], timeout=2)
    try:
        client.request(method, path, body=body, headers=headers or {})
        response = client.getresponse()
        data = response.read()
        return response.status, dict(response.getheaders()), json.loads(data) if data else None
    finally:
        client.close()


def post(server, body, headers=None):
    return request(server, 'POST', '/embed', json.dumps(body),
                   {'Content-Type': 'application/json', **(headers or {})})


def test_standalone_file_import_and_help_do_not_import_core_or_optional_packages(tmp_path):
    spec = importlib.util.spec_from_file_location('standalone_embedding', service.__file__)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.MODEL_TAG == 'bge-m3-d768'
    result = subprocess.run([sys.executable, '-I', service.__file__, '--help'], capture_output=True,
                            timeout=5, env={**os.environ, 'TEMP': str(tmp_path), 'TMP': str(tmp_path)})
    assert result.returncode == 0 and b'--manifest-sha256' in result.stdout
    assert not result.stderr
    assert not any('torch' in str(path) or 'transformers' in str(path) for path in tmp_path.rglob('*'))


def test_exact_model_admission_retains_read_only_inventory_until_close(tmp_path):
    selected = admission(tmp_path)
    assert selected.weight == 'model.safetensors' and not selected.closed
    assert set(selected.files) == set(model_files())
    if os.name == 'nt':
        with pytest.raises(OSError):
            (selected.model_dir / 'model.safetensors').write_bytes(b'changed')
    assert selected.close() and selected.close()


def test_public_constructors_cannot_forge_model_admission_or_ready_encoder(tmp_path):
    with pytest.raises(service.AdmissionError, match='MODEL_ADMISSION_REQUIRED'):
        service.ModelAdmission(tmp_path, REVISION, 'a' * 64, [], {}, 'model.safetensors')
    selected = admission(tmp_path)
    try:
        with pytest.raises(service.AdmissionError, match='MODEL_LOAD_REQUIRED'):
            service.AdmittedEncoder(FakeEncoder(), selected, cache_dir=tmp_path / 'cache')
        with pytest.raises(ValueError):
            service.make_server(FakeEncoder())
    finally:
        assert selected.close()


def test_admitted_public_identities_and_inventory_are_read_only(tmp_path):
    encoder, _ = loaded(tmp_path)
    try:
        for field in ('model_id', 'tag', 'dimensions', 'device', 'revision', 'ready'):
            with pytest.raises(AttributeError):
                setattr(encoder, field, 'changed')
        for field in ('model_dir', 'revision', 'manifest_hash'):
            with pytest.raises(AttributeError):
                setattr(encoder.admission, field, 'changed')
        with pytest.raises(TypeError):
            encoder.admission.files['extra.json'] = None
    finally:
        assert encoder.close()


def test_byte_identical_replacement_cannot_change_admitted_model_identity(tmp_path):
    selected = admission(tmp_path)
    target = selected.model_dir / 'config.json'
    replacement = tmp_path / 'same-model-config.json'
    replacement.write_bytes(target.read_bytes())
    try:
        if os.name == 'nt':
            with pytest.raises(OSError):
                os.replace(replacement, target)
            selected.verify_identity()
        else:
            os.replace(replacement, target)
            with pytest.raises(service.AdmissionError, match='MODEL_IDENTITY_CHANGED'):
                selected.verify_identity()
    finally:
        assert selected.close()


@pytest.mark.parametrize('revision,digest', [('main', 'a' * 64), ('a' * 39, 'a' * 64),
                                           ('a' * 40, 'invalid'), ('A' * 40, 'a' * 64)])
def test_unpinned_identity_is_rejected_before_file_access(tmp_path, revision, digest):
    with pytest.raises(service.AdmissionError) as failure:
        service.admit_model(tmp_path / 'absent', tmp_path / 'manifest', digest, revision)
    assert failure.value.code == 'IMMUTABLE_MODEL_IDENTITY_REQUIRED'


def test_manifest_and_model_tampering_are_rejected_before_loader(tmp_path):
    folder, path, digest = selected_model(tmp_path)
    with pytest.raises(service.AdmissionError, match='MANIFEST_CHANGED'):
        service.admit_model(folder, path, 'f' * 64, REVISION)
    (folder / 'model.safetensors').write_bytes(b'tampered')
    with pytest.raises(service.AdmissionError, match='MODEL_CHANGED'):
        service.admit_model(folder, path, digest, REVISION)


@pytest.mark.parametrize('edit', [
    lambda value: value.update(model='other/model'), lambda value: value.update(tag='bge-m3'),
    lambda value: value.update(dimensions=True), lambda value: value.update(revision='b' * 40),
    lambda value: value.update(schemaVersion=True), lambda value: value.update(command='run'),
    lambda value: value['files'].append(deepcopy(value['files'][0])),
    lambda value: value['files'][0].update(path='../outside'),
    lambda value: value['files'][0].update(path='CON.json'),
    lambda value: value['files'][0].update(sizeBytes=True),
    lambda value: value['files'][0].update(sha256='not-hashed'),
])
def test_invalid_manifest_records_fail_closed(tmp_path, edit):
    folder, path, digest = selected_model(tmp_path, manifest_edit=edit)
    with pytest.raises(service.AdmissionError):
        service.admit_model(folder, path, digest, REVISION)


@pytest.mark.parametrize('name,change', [
    ('config.json', lambda value: value.update(model_type='bert')),
    ('config.json', lambda value: value.update(hidden_size=768)),
    ('config.json', lambda value: value.update(architectures=['CustomModel'])),
    ('config.json', lambda value: value.update(auto_map={'AutoModel': 'model.Custom'})),
    ('tokenizer_config.json', lambda value: value.update(tokenizer_class='CustomTokenizer')),
    ('tokenizer_config.json', lambda value: value.update(model_max_length=1024)),
    ('tokenizer_config.json', lambda value: value.update(bos_token='other')),
    ('tokenizer.json', lambda value: value.update(model={'type': 'BPE'})),
])
def test_changed_model_or_tokenizer_identity_never_loads(tmp_path, name, change):
    files = model_files()
    value = json.loads(files[name])
    change(value)
    files[name] = json.dumps(value).encode()
    with pytest.raises(service.AdmissionError):
        admission(tmp_path, files)


def test_unexpected_remote_code_cache_or_extra_files_are_rejected(tmp_path):
    folder, path, digest = selected_model(tmp_path)
    (folder / 'model.py').write_bytes(b'no execution permitted')
    with pytest.raises(service.AdmissionError, match='MODEL_INVENTORY_MISMATCH'):
        service.admit_model(folder, path, digest, REVISION)
    (folder / 'model.py').unlink()
    (folder / '.cache').mkdir()
    with pytest.raises(service.AdmissionError, match='MODEL_INVENTORY_MISMATCH'):
        service.admit_model(folder, path, digest, REVISION)


def test_model_hardlinks_are_rejected(tmp_path):
    folder, path, digest = selected_model(tmp_path)
    os.link(folder / 'model.safetensors', tmp_path / 'unrelated-hardlink')
    with pytest.raises(service.AdmissionError):
        service.admit_model(folder, path, digest, REVISION)


@pytest.mark.parametrize('mapping,extra,valid', [
    ({'encoder.layer': 'model-00001-of-00001.safetensors'}, {}, True),
    ({'layer': '../outside.safetensors'}, {}, False),
    ({'layer': 'model-00001-of-00002.safetensors'}, {}, False),
    ({'layer': 'pytorch_model-00001-of-00001.bin'}, {}, False),
    ({'layer': 'model-00001-of-00001.safetensors'}, {'model-00002-of-00002.safetensors': b'extra'}, False),
])
def test_shard_map_matches_complete_exact_inventory(tmp_path, mapping, extra, valid):
    files = model_files()
    files.pop('model.safetensors')
    files['model.safetensors.index.json'] = json.dumps({'weight_map': mapping, 'metadata': {}}).encode()
    for name in mapping.values():
        if '/' not in name:
            files[name] = b'synthetic shard'
    files.update(extra)
    if valid:
        selected = admission(tmp_path, files)
        assert selected.weight == 'model.safetensors.index.json'
        assert selected.close()
    else:
        with pytest.raises(service.AdmissionError):
            admission(tmp_path, files)


def test_ambiguous_weights_are_rejected_even_when_all_hashes_match(tmp_path):
    files = model_files()
    files['pytorch_model.bin'] = b'synthetic safe loader fixture'
    with pytest.raises(service.AdmissionError, match='MODEL_WEIGHT_SELECTION_INVALID'):
        admission(tmp_path, files)


def test_normalization_crops_then_normalizes_and_handles_large_finite_scalars():
    vector = [1.] + [0.] * 767 + [2.] * 256
    result = service.normalize_vectors([vector])[0]
    assert len(result) == 768 and result[0] == 1 and sum(value * value for value in result) == 1
    result = service.normalize_vectors([[1e308] * 1024])[0]
    assert math.isclose(sum(value * value for value in result), 1)


@pytest.mark.parametrize('vector', [[0.] * 1024, [math.nan] * 1024, [math.inf] * 1024,
                                   [1.] * 767, [1.] * 4097, [True] * 1024,
                                   [0.] * 768 + [1.] * 256])
def test_invalid_vectors_never_enter_memory(vector):
    with pytest.raises(ValueError):
        service.normalize_vectors([vector])


@pytest.mark.parametrize('requested,available,expected', [('auto', False, ['cpu']),
    ('auto', True, ['cuda']), ('cpu', True, ['cpu']), ('cuda', False, ['cuda'])])
def test_device_request_semantics_and_offline_loader_environment(tmp_path, monkeypatch, requested, available, expected):
    selected = admission(tmp_path)
    calls = []
    for key in ('HF_HUB_OFFLINE', 'TRANSFORMERS_OFFLINE', 'HF_HUB_DISABLE_TELEMETRY',
                'TOKENIZERS_PARALLELISM', 'DO_NOT_TRACK'):
        monkeypatch.delenv(key, raising=False)
    def factory(folder, device):
        calls.append(device)
        assert os.environ['HF_HUB_OFFLINE'] == os.environ['TRANSFORMERS_OFFLINE'] == '1'
        assert os.environ['HF_HUB_DISABLE_TELEMETRY'] == '1'
        return FakeEncoder(folder, device)
    encoder = service.load_encoder(selected.model_dir, requested, admission=selected,
                                   factory=factory, cuda_available=available)
    assert calls == expected and encoder.revision == REVISION
    assert encoder.close()


def test_cuda_init_failure_has_one_cpu_fallback_and_cpu_failure_has_none(tmp_path):
    selected = admission(tmp_path)
    calls = []
    def factory(folder, device):
        calls.append(device)
        if device == 'cuda':
            raise RuntimeError('private driver details')
        return FakeEncoder(folder, device)
    encoder = service.load_encoder(selected.model_dir, 'cuda', admission=selected,
                                   factory=factory, cuda_available=True)
    assert calls == ['cuda', 'cpu'] and encoder.device == 'cpu'
    assert encoder.close()
    other = tmp_path / 'other'
    other.mkdir()
    selected = admission(other)
    calls.clear()
    def fail(folder, device):
        calls.append(device)
        raise RuntimeError('private loader text')
    with pytest.raises(service.AdmissionError) as failure:
        service.load_encoder(selected.model_dir, 'cpu', admission=selected, factory=fail, cuda_available=False)
    assert calls == ['cpu'] and selected.closed and 'private' not in str(failure.value)


@pytest.mark.parametrize('field,value', [('model_id', 'other/model'), ('tag', 'other'),
                                        ('dimensions', 1024), ('revision', 'b' * 40)])
def test_loader_identity_mismatch_cannot_publish_health(tmp_path, field, value):
    selected = admission(tmp_path)
    fake = FakeEncoder()
    setattr(fake, field, value)
    with pytest.raises(service.AdmissionError):
        service.load_encoder(selected.model_dir, 'cpu', admission=selected,
                             factory=lambda *_: fake, cuda_available=False)
    assert selected.closed and fake.closed


def test_failed_optional_import_closes_model_admission(tmp_path, monkeypatch):
    import builtins
    selected = admission(tmp_path)
    original = builtins.__import__
    def no_optional(name, *args, **kwargs):
        if name == 'torch':
            raise ImportError('private dependency path')
        return original(name, *args, **kwargs)
    monkeypatch.setattr(builtins, '__import__', no_optional)
    with pytest.raises(service.AdmissionError) as failure:
        service.load_encoder(selected.model_dir, admission=selected)
    assert selected.closed and 'private' not in str(failure.value)


def test_cache_and_token_paths_are_isolated_before_any_optional_import(tmp_path, monkeypatch):
    import builtins
    selected = admission(tmp_path)
    cache = tmp_path / 'new-runtime-cache'
    prior = tmp_path / 'existing-user-cache'
    prior.mkdir()
    token = prior / 'token'
    token.write_bytes(b'existing private token fixture')
    for name in _ENVIRONMENT:
        monkeypatch.setenv(name, str(prior / name))
    imports = []
    original = builtins.__import__
    def no_optional(name, *args, **kwargs):
        if name == 'torch':
            imports.append(name)
            assert cache.is_dir()
            for variable in ('HF_HOME', 'HF_HUB_CACHE', 'HF_ASSETS_CACHE', 'TRANSFORMERS_CACHE',
                             'HF_TOKEN_PATH', 'TORCH_HOME', 'TORCH_EXTENSIONS_DIR', 'TORCHINDUCTOR_CACHE_DIR',
                             'CUDA_CACHE_PATH'):
                assert os.path.commonpath((str(cache), os.environ[variable])) == str(cache)
            assert os.environ['HF_TOKEN'] == os.environ['HUGGING_FACE_HUB_TOKEN'] == ''
            assert os.environ['HF_HUB_DISABLE_IMPLICIT_TOKEN'] == '1'
            assert os.environ['HF_HUB_OFFLINE'] == os.environ['TRANSFORMERS_OFFLINE'] == '1'
            raise ImportError('fixture: optional dependency unavailable')
        return original(name, *args, **kwargs)
    monkeypatch.setattr(builtins, '__import__', no_optional)
    with pytest.raises(service.AdmissionError, match='MODEL_LOAD_FAILED'):
        service.load_encoder(selected.model_dir, admission=selected, cache_dir=cache)
    assert imports == ['torch'] and selected.closed
    assert token.read_bytes() == b'existing private token fixture'


def test_existing_cache_is_rejected_before_factory_and_preserved(tmp_path):
    selected = admission(tmp_path)
    cache = tmp_path / 'existing-cache'
    cache.mkdir()
    marker = cache / 'unrelated'
    marker.write_bytes(b'preserved')
    def forbidden(*args, **kwargs):
        pytest.fail('existing cache must be rejected before model loading')
    with pytest.raises(service.AdmissionError):
        service.load_encoder(selected.model_dir, 'cpu', admission=selected,
                             factory=forbidden, cuda_available=False, cache_dir=cache)
    assert selected.closed and marker.read_bytes() == b'preserved'


def test_failed_factory_cleanup_retains_admission_until_explicit_retry(tmp_path):
    selected = admission(tmp_path)
    fake = FakeEncoder()
    fake.tag, fake.close_allowed = 'invalid', False
    with pytest.raises(service.AdmissionError, match='MODEL_CLEANUP_PENDING') as failure:
        service.load_encoder(selected.model_dir, 'cpu', admission=selected,
                             factory=lambda *_: fake, cuda_available=False)
    assert len(failure.value.owners) == 1 and not selected.closed and not fake.closed
    owner = failure.value.owners[0]
    assert not owner.close() and not selected.closed
    if os.name == 'nt':
        with pytest.raises(OSError):
            (selected.model_dir / 'config.json').write_bytes(b'cannot replace while retained')
    fake.close_allowed = True
    assert owner.close() and selected.closed and fake.closed


@pytest.mark.parametrize('close_allowed', [True, False])
def test_post_load_inventory_failure_closes_or_retains_actual_encoder_before_pins(tmp_path, close_allowed):
    selected = admission(tmp_path)
    fake = FakeEncoder()
    fake.close_allowed = close_allowed
    extra = selected.model_dir / 'unexpected-after-load.json'
    def factory(*args):
        extra.write_bytes(b'changed inventory fixture')
        return fake
    with pytest.raises(service.AdmissionError) as failure:
        service.load_encoder(selected.model_dir, 'cpu', admission=selected,
                             factory=factory, cuda_available=False)
    if close_allowed:
        assert failure.value.code == 'MODEL_LOAD_FAILED' and fake.closed and selected.closed
    else:
        assert failure.value.code == 'MODEL_CLEANUP_PENDING' and not fake.closed and not selected.closed
        owner, = failure.value.owners
        fake.close_allowed = True
        assert owner.close() and fake.closed and selected.closed
    assert extra.read_bytes() == b'changed inventory fixture'


def test_loopback_health_and_original_text_match_existing_adapter_contract(tmp_path):
    with serving(tmp_path) as (server, encoder, fake):
        status, headers, health = request(server)
        assert status == 200 and health == {'ok': True, 'model': 'BAAI/bge-m3', 'tag': 'bge-m3-d768',
                                          'dims': 768, 'device': 'cpu', 'revision': REVISION}
        text = '  Aku suka Hikari.\nDo not add a query prefix.  '
        status, _, response = post(server, {'texts': [text], 'task_type': 'query'})
        assert status == 200 and fake.calls == [([text], 'query')]
        assert response['model'] == 'bge-m3-d768' and response['revision'] == REVISION
        assert len(response['embeddings'][0]) == 768 and response['embeddings'][0][0] == 1
        assert headers['Cache-Control'] == 'no-store' and headers['X-Content-Type-Options'] == 'nosniff'
        assert headers['Connection'] == 'close' and 'Access-Control-Allow-Origin' not in headers


@pytest.mark.parametrize('headers', [{'Origin': 'https://example.invalid'}, {'Origin': ''},
                                    {'Host': 'external.invalid'}, {'Host': 'localhost:1'}])
def test_origin_and_rebinding_cannot_use_loopback_model(tmp_path, headers):
    with serving(tmp_path) as (server, _, fake):
        assert request(server, headers=headers)[0] == 403
        assert post(server, {'texts': ['private']}, headers)[0] == 403
        assert not fake.calls


@pytest.mark.parametrize('body', [{'texts': []}, {'texts': ['x'] * 9}, {'texts': ['']},
    {'texts': [' ']}, {'texts': ['x' * 20001]}, {'texts': ['nul\0']}, {'texts': [1]},
    {'texts': ['x'], 'task_type': 'other'}, {'texts': ['x'], 'command': 'run'}])
def test_invalid_requests_never_enter_encoding_queue(tmp_path, body):
    with serving(tmp_path) as (server, _, fake):
        assert post(server, body)[0] == 400
        assert not fake.calls


@pytest.mark.parametrize('body,headers', [
    ('{"texts":["first"],"texts":["second"]}', {'Content-Type': 'application/json'}),
    ('{"texts":["x"],"bad":NaN}', {'Content-Type': 'application/json'}),
    ('texts=x', {'Content-Type': 'application/x-www-form-urlencoded'}),
    ('{}', {'Content-Type': 'application/json', 'Content-Encoding': 'gzip'}),
    ('{}', {'Content-Type': 'application/json', 'Transfer-Encoding': 'chunked'}),
])
def test_ambiguous_or_encoded_json_is_rejected(tmp_path, body, headers):
    with serving(tmp_path) as (server, _, fake):
        assert request(server, 'POST', '/embed', body, headers)[0] == 400
        assert not fake.calls


@pytest.mark.parametrize('result', [[[0.] * 1024], [[math.nan] * 1024], [[1.] * 4],
                                   [[1.] * 1024] * 2])
def test_invalid_encoder_result_is_safe_unavailable_response(tmp_path, result, capsys):
    with serving(tmp_path) as (server, _, fake):
        fake.result = result
        status, _, body = post(server, {'texts': ['private text']})
        assert status == 503 and body == {'ok': False, 'error': 'Embedding unavailable'}
        assert 'private' not in str(body)
    assert not capsys.readouterr().err


def test_duplicate_host_and_content_length_are_rejected(tmp_path):
    with serving(tmp_path) as (server, _, fake):
        port = server.server_address[1]
        for raw in (
            f'GET /health HTTP/1.1\r\nHost: localhost:{port}\r\nHost: localhost:{port}\r\n\r\n',
            f'POST /embed HTTP/1.1\r\nHost: localhost:{port}\r\nContent-Type: application/json\r\n'
            'Content-Length: 2\r\nContent-Length: 2\r\n\r\n{}',
        ):
            with socket.create_connection(('127.0.0.1', port), timeout=2) as client:
                client.sendall(raw.encode())
                response = client.recv(4096)
                assert b'403' in response.split(b'\r\n')[0] or b'400' in response.split(b'\r\n')[0]
        assert not fake.calls


def test_body_header_connection_and_queue_limits_are_enforced(tmp_path):
    with serving(tmp_path, max_connections=1, socket_timeout=.15) as (server, _, fake):
        port = server.server_address[1]
        with socket.create_connection(('127.0.0.1', port), timeout=2) as held:
            held.sendall(f'GET /health HTTP/1.1\r\nHost: localhost:{port}\r\n'.encode())
            deadline = time.monotonic() + 1
            while server.slots.acquire(blocking=False):
                server.slots.release()
                assert time.monotonic() < deadline
                time.sleep(.005)
            assert request(server)[0] == 503
        time.sleep(.02)
        assert request(server, 'POST', '/embed', None, {'Content-Type': 'application/json',
                       'Content-Length': str(service.MAX_BODY_BYTES + 1)})[0] == 400
        assert not fake.calls


def test_saturated_connections_read_503_after_headers_and_bounded_bodies(tmp_path):
    with serving(tmp_path, max_connections=1) as (server, _, fake):
        assert server.slots.acquire(blocking=False)
        try:
            for index in range(24):
                if index % 2:
                    assert post(server, {'texts': ['bounded rejected text']})[0] == 503
                else:
                    assert request(server)[0] == 503
            assert not fake.calls
            with server.request_condition:
                assert server.request_condition.wait_for(lambda: not server.requests, timeout=2)
        finally:
            server.slots.release()


class RejectedSocket:
    def __init__(self, chunks):
        self.chunks, self.reads, self.timeouts = list(chunks), [], []

    def settimeout(self, timeout):
        self.timeouts.append(timeout)

    def recv(self, size):
        self.reads.append(size)
        if not self.chunks:
            return b''
        chunk = self.chunks.pop(0)
        if len(chunk) > size:
            self.chunks.insert(0, chunk[size:])
        return chunk[:size]


def test_rejection_drains_split_headers_and_exact_bounded_body():
    connection = RejectedSocket([b'POST /embed HTTP/1.1\r\nHost: localhost:8011\r\n',
        b'Content-Length: 6\r\n\r\n12', b'34', b'56', b'unread next request'])
    service._discard_rejected_request(connection, .1)
    assert connection.chunks == [b'unread next request']
    assert connection.reads[-2:] == [4, 2]
    assert all(0 < timeout <= .1 for timeout in connection.timeouts)


def test_rejection_drain_has_one_total_deadline_against_header_trickles(monkeypatch):
    times = iter([0, .01, .05, .1])
    monkeypatch.setattr(service, 'monotonic', lambda: next(times))
    connection = RejectedSocket([b'G', b'E', b'T'])
    service._discard_rejected_request(connection, .1)
    assert connection.chunks == [b'T'] and connection.timeouts == pytest.approx([.09, .05])


@pytest.mark.parametrize('framing', [
    b'Content-Length: 1048577', b'Content-Length: 2\r\nContent-Length: 2',
    b'Content-Length: invalid', b'Content-Length', b'Transfer-Encoding: chunked',
])
def test_rejection_drain_never_reads_unbounded_or_ambiguous_body(framing):
    body = b'unread untrusted body'
    connection = RejectedSocket([b'POST /embed HTTP/1.1\r\n' + framing + b'\r\n\r\n', body])
    service._discard_rejected_request(connection, .1)
    assert connection.chunks == [body] and len(connection.reads) == 1


def test_rejection_drain_caps_total_header_bytes():
    connection = RejectedSocket([b'GET /health HTTP/1.1\r\nX-Header: ' + b'x' * 30_000])
    service._discard_rejected_request(connection, .1)
    assert sum(connection.reads) == 4096 + 16_384
    assert all(size <= 8192 for size in connection.reads) and connection.chunks


def test_server_close_interrupts_and_retires_owned_incomplete_request_sockets(tmp_path):
    with serving(tmp_path, max_connections=1) as (server, encoder, fake):
        port = server.server_address[1]
        with socket.create_connection(('127.0.0.1', port), timeout=2) as client:
            client.sendall(f'POST /embed HTTP/1.1\r\nHost: localhost:{port}\r\n'.encode())
            with server.request_condition:
                assert server.request_condition.wait_for(lambda: bool(server.requests), timeout=2)
            server.shutdown()
            assert server.server_close()
            assert not server.requests and encoder.closed and not fake.calls
            assert server.slots.acquire(blocking=False)
            server.slots.release()


def test_failed_native_request_close_retains_descriptor_for_explicit_retry(tmp_path, monkeypatch):
    with serving(tmp_path) as (server, _, _):
        left, right = socket.socketpair()
        marker = object()
        descriptor = left.detach()
        server.detached_requests[marker] = descriptor
        original = socket.close
        calls = []
        def refuse_once(handle):
            calls.append(handle)
            if len(calls) == 1:
                raise OSError('injected native socket close refusal')
            original(handle)
        monkeypatch.setattr(socket, 'close', refuse_once)
        server.shutdown()
        try:
            assert not server.server_close()
            assert server.detached_requests == {marker: descriptor}
            assert server.server_close() and not server.detached_requests
            assert calls == [descriptor, descriptor]
        finally:
            if server.detached_requests:
                original(server.detached_requests.pop(marker))
            right.close()


@pytest.mark.parametrize('headers', [
    'X-Long: ' + 'x' * 8192 + '\r\n',
    'X-One: ' + 'x' * 6000 + '\r\nX-Two: ' + 'x' * 6000 + '\r\nX-Three: ' + 'x' * 6000 + '\r\n',
    ''.join(f'X-{index}: x\r\n' for index in range(32)),
])
def test_oversized_headers_are_rejected_without_encoding(tmp_path, headers):
    with serving(tmp_path) as (server, _, fake):
        port = server.server_address[1]
        with socket.create_connection(('127.0.0.1', port), timeout=2) as client:
            client.sendall((f'GET /health HTTP/1.1\r\nHost: localhost:{port}\r\n' + headers + '\r\n').encode())
            response = client.recv(4096)
            assert b'431' in response.split(b'\r\n')[0]
        assert not fake.calls


def test_truncated_body_is_rejected_without_encoding_or_raw_logs(tmp_path, capsys):
    with serving(tmp_path, socket_timeout=.15) as (server, _, fake):
        port = server.server_address[1]
        with socket.create_connection(('127.0.0.1', port), timeout=2) as client:
            client.sendall((f'POST /embed HTTP/1.1\r\nHost: localhost:{port}\r\n'
                            'Content-Type: application/json\r\nContent-Length: 100\r\n\r\n'
                            '{"texts":["private incomplete body').encode())
            client.shutdown(socket.SHUT_WR)
            response = client.recv(4096)
            assert b'400' in response.split(b'\r\n')[0]
        assert not fake.calls
    assert not capsys.readouterr().err


def test_query_priority_and_single_encoder_owner_preserve_order(tmp_path):
    encoder, fake = loaded(tmp_path)
    fake.hold = True
    work = service.EncodingQueue(encoder, capacity=2, timeout=2)
    with ThreadPoolExecutor(max_workers=3) as pool:
        first = pool.submit(work.encode, ['first document'], 'document')
        assert fake.entered.wait(1)
        second = pool.submit(work.encode, ['second document'], 'document')
        query = pool.submit(work.encode, ['query'], 'query')
        deadline = time.monotonic() + 1
        while work.items.qsize() < 2:
            assert time.monotonic() < deadline
            time.sleep(.005)
        with pytest.raises(queue.Full):
            work.encode(['overflow'], 'query')
        fake.release.set()
        assert first.result() and second.result() and query.result()
    assert fake.calls == [(['first document'], 'document'), (['query'], 'query'), (['second document'], 'document')]
    assert work.close()


def test_timeout_and_close_never_release_model_pins_before_actual_encoding_stops(tmp_path):
    encoder, fake = loaded(tmp_path)
    fake.hold = True
    work = service.EncodingQueue(encoder, timeout=.04)
    with pytest.raises(TimeoutError):
        work.encode(['slow fixture'], 'document')
    assert work.close(timeout=0) is False and not encoder.ready and not encoder.admission.closed
    if os.name == 'nt':
        with pytest.raises(OSError):
            (encoder.admission.model_dir / 'config.json').write_bytes(b'cannot change while worker active')
    fake.release.set()
    assert work.close(timeout=1) and encoder.admission.closed


def test_failed_model_close_retains_pins_for_explicit_retry_without_logs(tmp_path, capsys):
    encoder, fake = loaded(tmp_path)
    fake.close_allowed = False
    work = service.EncodingQueue(encoder)
    assert work.close(timeout=1) is False and not encoder.admission.closed
    fake.close_allowed = True
    assert work.close(timeout=1) and encoder.admission.closed
    assert not capsys.readouterr().err


def test_unadmitted_public_binding_or_closed_encoder_cannot_start_server(tmp_path):
    encoder, _ = loaded(tmp_path)
    with pytest.raises(ValueError):
        service.make_server(encoder, '0.0.0.0')
    assert encoder.close()
    with pytest.raises(ValueError):
        service.make_server(encoder)


@pytest.mark.skipif(os.name != 'nt', reason='Windows exclusive socket option')
def test_ephemeral_service_owns_its_loopback_port_exclusively(tmp_path):
    encoder, _ = loaded(tmp_path)
    server = service.make_server(encoder, port=0)
    try:
        assert server.socket.getsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE)
        assert not server.socket.getsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR)
    finally:
        assert server.server_close()


@pytest.mark.skipif(os.name != 'nt', reason='Windows Job process and socket ownership')
def test_native_job_starts_standalone_service_with_owned_readiness(tmp_path):
    model, manifest, digest = selected_model(tmp_path)
    script = tmp_path / 'bge-startup-fixture.py'
    script.write_text(f'''
import runpy
import sys

entry = runpy.run_path({str(service.__file__)!r})['main']
scope = entry.__globals__
load = scope['load_encoder']

class Encoder:
    model_id, tag, dimensions = scope['MODEL_ID'], scope['MODEL_TAG'], scope['DIMENSIONS']

    def __init__(self, directory, device):
        self.device = device

    def encode(self, texts, task_type):
        return [[1.] + [0.] * 767 for _ in texts]

def load_fixture(model_dir, requested, **kwargs):
    return load(model_dir, requested, **kwargs, factory=Encoder, cuda_available=False)

scope['load_encoder'] = load_fixture
sys.exit(entry())
''', encoding='utf-8')
    (tmp_path / 'temp').mkdir()
    executable = Path(getattr(sys, '_base_executable', sys.executable)).resolve(strict=True)
    launch = ProcessCommand(executable, ('-I', '-S', '-B', str(script),
        '--model-dir', str(model), '--manifest', str(manifest), '--manifest-sha256', digest,
        '--revision', REVISION, '--cache-dir', str(tmp_path / 'cache'), '--device', 'cpu'),
        tmp_path, isolated_environment(Path(os.environ['SystemRoot']), tmp_path))
    running = start_managed_bge(launch, revision=REVISION, device='cpu', timeout_seconds=15.)
    admitted = replace(running, embedding_fingerprint='1' * 64)

    async def verify_owned_requests():
        provider = ManagedLocalEmbedding(admitted)
        try:
            identity = await provider.embedding_identity()
            assert identity['providerFingerprint'] == admitted.embedding_fingerprint
            result = await provider.embed({'texts': ['Fixture document'], 'taskType': 'document'})
            assert result['revision'] == REVISION and len(result['vectors'][0]) == 768
        finally:
            await provider.aclose()

    async def reject_other_process():
        with socket.create_server(('127.0.0.1', 0)) as listener:
            port = listener.getsockname()[1]
            provider = ManagedLocalEmbedding(replace(admitted, base_url=f'http://127.0.0.1:{port}'))
            try:
                with pytest.raises(ProviderError) as error:
                    await provider.embed({'texts': ['This text must stay local to its owner']})
                assert error.value.code == 'NETWORK'
                listener.settimeout(1)
                connection, _ = listener.accept()
                with connection:
                    connection.settimeout(1)
                    assert connection.recv(1024) == b''
            finally:
                await provider.aclose()
    try:
        port = int(running.base_url.rsplit(':', 1)[-1])
        server = SimpleNamespace(server_address=('127.0.0.1', port))
        status, _, health = request(server)
        assert status == 200 and health['revision'] == REVISION and health['device'] == 'cpu'
        assert running.running
        asyncio.run(verify_owned_requests())
        asyncio.run(reject_other_process())
        with pytest.raises(OSError):
            (model / 'config.json').write_bytes(b'blocked')
    finally:
        assert running.close()
    assert not running.running and not running.cleanup_pending
    assert hashlib.sha256(manifest.read_bytes()).hexdigest() == digest
    (model / 'config.json').write_bytes(b'fixture lease released')


def test_cli_invalid_metadata_is_safe_and_does_not_load_or_bind(tmp_path, monkeypatch, capsys):
    def forbidden(*args, **kwargs):
        pytest.fail('invalid manifest attempted model load/server bind')
    monkeypatch.setattr(service, 'load_encoder', forbidden)
    monkeypatch.setattr(service, 'make_server', forbidden)
    assert service.main(['--model-dir', str(tmp_path / 'missing'), '--manifest', str(tmp_path / 'manifest'),
                         '--manifest-sha256', 'a' * 64, '--revision', 'main']) == 1
    message = capsys.readouterr().err
    assert 'unavailable' in message and str(tmp_path) not in message


def startup_arguments():
    return ['--model-dir', 'model', '--manifest', 'manifest.json',
            '--manifest-sha256', 'e' * 64, '--revision', REVISION]


@pytest.mark.parametrize(('options', 'port', 'ready'), [
    (['--device', 'cpu', '--port', '0', '--startup-token', 'c' * 64], 0, True),
    (['--device', 'cpu', '--port', '8020'], 8020, False),
])
def test_managed_cli_acknowledges_its_bound_service_before_serving(monkeypatch, capsys, options, port, ready):
    selected = object()
    encoder = SimpleNamespace(device='cpu', revision=REVISION)
    calls = []
    monkeypatch.setattr(service, 'admit_model', lambda *args: selected)

    def load(model_dir, device, *, admission, cache_dir):
        assert (model_dir, device, admission, cache_dir) == ('model', 'cpu', selected, None)
        calls.append('loaded')
        return encoder

    def serve():
        calls.append('serving')
        output = capsys.readouterr().out.splitlines()
        if ready:
            line, = output
            assert json.loads(line) == {'kind': 'amika_bge_ready', 'token': 'c' * 64,
                                        'port': 49152, 'revision': REVISION, 'device': 'cpu'}
        else:
            assert not output

    def close():
        calls.append('closed')
        return True

    def bind(loaded_encoder, host, requested_port):
        assert (loaded_encoder, host, requested_port) == (encoder, '127.0.0.1', port)
        assert not capsys.readouterr().out
        calls.append('bound')
        return SimpleNamespace(server_address=('127.0.0.1', port or 49152),
                               serve_forever=serve, server_close=close)

    monkeypatch.setattr(service, 'load_encoder', load)
    monkeypatch.setattr(service, 'make_server', bind)
    assert service.main(startup_arguments() + options) == 0
    assert calls == ['loaded', 'bound', 'serving', 'closed']
    assert not capsys.readouterr().out


@pytest.mark.parametrize('options', [
    ['--port', '0'],
    ['--port', '0', '--startup-token', 'c' * 64],
    ['--port', '0', '--device', 'cpu', '--startup-token', 'B' * 64],
    ['--port', '8011', '--device', 'cpu', '--startup-token', 'c' * 64],
    ['--port', '0', '--device', 'cpu', '--host', '::1', '--startup-token', 'c' * 64],
])
def test_managed_cli_rejects_invalid_options_before_admitting_model(monkeypatch, capsys, options):
    monkeypatch.setattr(service, 'admit_model', lambda *args: pytest.fail('model admission attempted'))
    with pytest.raises(SystemExit) as error:
        service.main(startup_arguments() + options)
    assert error.value.code == 2
    captured = capsys.readouterr()
    assert not captured.out and 'c' * 64 not in captured.err and 'B' * 64 not in captured.err


@pytest.mark.parametrize('failure', ['bind', 'identity', 'stdout'])
def test_managed_cli_closes_owned_resources_on_failed_startup(monkeypatch, capsys, failure):
    calls = []

    def close_encoder():
        calls.append('encoder')
        return True

    def close_server():
        calls.append('server')
        return close_encoder()

    def bind(*args):
        if failure == 'bind':
            raise OSError('fixture bind failed')
        return SimpleNamespace(server_address=('127.0.0.1', 49152), server_close=close_server,
                               serve_forever=lambda: pytest.fail('failed startup began servicing'))

    if failure == 'stdout':
        def write(message, *, flush=False, file=None):
            if file is service.sys.stderr:
                return print(message, file=file)
            assert flush
            raise BrokenPipeError('fixture pipe closed')
        monkeypatch.setattr(service, 'print', write, raising=False)

    encoder = SimpleNamespace(device='cuda' if failure == 'identity' else 'cpu',
                              revision=REVISION, close=close_encoder)
    monkeypatch.setattr(service, 'admit_model', lambda *args: object())
    monkeypatch.setattr(service, 'load_encoder', lambda *args, **kwargs: encoder)
    monkeypatch.setattr(service, 'make_server', bind)
    options = ['--port', '0', '--device', 'cpu', '--startup-token', 'c' * 64]
    assert service.main(startup_arguments() + options) == 1
    assert calls == (['encoder'] if failure == 'bind' else ['server', 'encoder'])
    captured = capsys.readouterr()
    assert not captured.out and 'c' * 64 not in captured.err and 'unavailable' in captured.err


def test_default_encoder_uses_offline_safe_loader_and_cls_truncation(tmp_path, monkeypatch):
    selected = admission(tmp_path)
    calls = []
    class Values:
        def __getitem__(self, key):
            assert key == (slice(None), 0)
            calls.append('cls')
            return self
        def float(self):
            return self
        def cpu(self):
            return self
        def tolist(self):
            return [[2.] + [0.] * 1023]
    class Model:
        config = SimpleNamespace(**service._MODEL_CONFIG)
        def to(self, device):
            calls.append(('to', device))
            return self
        def eval(self):
            calls.append('eval')
        def __call__(self, **tokens):
            return SimpleNamespace(last_hidden_state=Values())
    class Tokenizer:
        vocab_size = 250002
        def __call__(self, texts, **kwargs):
            calls.append(('tokens', list(texts), kwargs))
            return {'input_ids': SimpleNamespace(to=lambda device: 'ids')}
    class Auto:
        def __init__(self, value):
            self.value = value
        def from_pretrained(self, folder, **kwargs):
            calls.append(('load', folder, kwargs))
            assert kwargs['local_files_only'] is True and kwargs['trust_remote_code'] is False
            assert kwargs['token'] is False
            return self.value
    @contextmanager
    def inference():
        yield
    torch = SimpleNamespace(float16='fp16', float32='fp32', inference_mode=inference,
                            cuda=SimpleNamespace(is_available=lambda: False))
    transformers = SimpleNamespace(AutoModel=Auto(Model()), AutoTokenizer=Auto(Tokenizer()))
    monkeypatch.setitem(sys.modules, 'torch', torch)
    monkeypatch.setitem(sys.modules, 'transformers', transformers)
    encoder = service.load_encoder(selected.model_dir, admission=selected)
    assert encoder.encode(['unchanged query'], 'query')[0][0] == 1
    options = [call[2] for call in calls if isinstance(call, tuple) and call[0] == 'load']
    assert all(option['cache_dir'] == str(encoder.cache_dir / 'transformers') for option in options)
    assert options[1]['weights_only'] is True and options[1]['use_safetensors'] is True
    assert options[1]['torch_dtype'] == 'fp32' and 'cls' in calls
    token_call = next(call for call in calls if isinstance(call, tuple) and call[0] == 'tokens')
    assert token_call[1] == ['unchanged query'] and token_call[2]['max_length'] == 1024
    assert encoder.close()
