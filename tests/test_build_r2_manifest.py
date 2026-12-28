"""Offline R2 publication preparation, without cloud credentials or HTTP calls."""

import hashlib
import json
from pathlib import Path
import subprocess
import sys

import pytest

from amika.setup.engine_manifest import read_manifest
from test_engine_catalog import catalog

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / 'scripts' / 'build_r2_manifest.py'
BASE = 'https://downloads.example.com'


def build(tmp_path, *mappings, template=None, base=BASE, output=None):
    args = [sys.executable, str(SCRIPT), '--stage-dir', str(tmp_path / 'stage'),
            '--base-url', base, '--output', str(output or tmp_path / 'catalog.json')]
    if template is not None:
        path = tmp_path / 'template.json'
        path.write_text(json.dumps(template), encoding='utf-8')
        args.extend(['--template', str(path)])
    for mapping in mappings:
        args.extend(['--map', mapping])
    return subprocess.run(args, cwd=tmp_path, capture_output=True, text=True, timeout=20)


def stage(tmp_path, key='engines/sdcpp/windows-vulkan.zip', blob=b'fixture-sdcpp-vulkan-bytes'):
    path = tmp_path / 'stage' / key
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(blob)
    return path


def test_build_r2_manifest_rewrites_urls_hashes_and_validates(tmp_path):
    blob = stage(tmp_path)
    template = {'schemaVersion': 3, 'components': [{
        'id': 'sdcpp-vulkan', 'name': 'sd-cli Vulkan runtime',
        'url': 'https://old.example.com/windows-vulkan.zip', 'sha256': '0' * 64, 'sizeBytes': 1,
        'licenseName': 'MIT', 'licenseUrl': 'https://opensource.org/license/mit',
        'kind': 'zip', 'destination': 'engines/sdcpp', 'required': True,
        'engines': ['sdcpp'], 'role': 'runtime', 'variant': 'vulkan',
        'when': {'gpuVendor': 'any', 'os': 'windows'},
    }]}
    run = build(tmp_path, 'sdcpp-vulkan=engines/sdcpp/windows-vulkan.zip', template=template)
    assert run.returncode == 0, run.stderr
    component, = read_manifest(tmp_path / 'catalog.json').components
    assert component.url == BASE + '/engines/sdcpp/windows-vulkan.zip'
    assert component.size_bytes == blob.stat().st_size
    assert component.sha256 == hashlib.sha256(blob.read_bytes()).hexdigest()
    assert component.version == 'sha256-' + component.sha256
    assert 'sdcpp/vulkan' in run.stdout and str(component.size_bytes) in run.stdout


def test_reference_groups_and_variants_keep_unmapped_metadata(tmp_path, monkeypatch):
    monkeypatch.setenv('PYTHONIOENCODING', 'ascii')
    stage(tmp_path, 'gpu/cuda.zip', b'cuda')
    stage(tmp_path, 'gpu/vulkan.zip', b'vulkan')
    model = stage(tmp_path, 'models/模型 1.gguf', b'a' * (1024**2 + 17))
    legacy = ROOT / 'tests/fixtures/managed-engines-v2.json'
    result = build(tmp_path, 'sd-cli:cuda12=gpu/cuda.zip', 'sd-cli:vulkan=gpu/vulkan.zip',
                   'models[0]=models/模型 1.gguf', base=BASE + '/catalog/v2/',
                   template=json.loads(legacy.read_bytes()))
    assert result.returncode == 0, result.stderr
    path = tmp_path / 'catalog.json'
    original = {item.id: item for item in read_manifest(legacy).components}
    manifest = read_manifest(path)
    assert manifest.schema_version == 2
    entries = {item.id: item for item in manifest.components}
    assert entries['models[0]'].url == BASE + '/catalog/v2/models/%E6%A8%A1%E5%9E%8B%201.gguf'
    assert entries['models[0]'].sha256 == hashlib.sha256(model.read_bytes()).hexdigest()
    assert entries['sd-cli:vulkan'].size_bytes == 6 and entries['sd-cli:cuda12'].size_bytes == 4
    assert entries['cudart'] == original['cudart']
    assert 'sdcpp/cuda12' in result.stdout and 'sdcpp/vulkan' in result.stdout
    assert hashlib.sha256(path.read_bytes()).hexdigest() in result.stdout
    assert str(tmp_path) not in result.stdout


@pytest.mark.parametrize('engine,variant', [('bge', 'cpu'), ('bge', 'cu128'), ('comfyui', '')])
def test_schema_four_mirror_preserves_bootstrap_contract(tmp_path, engine, variant):
    contract, manifest, wire = catalog(engine, variant)
    entry = next(item for item in manifest.components if item.role == 'package')
    key = 'public/' + entry.url.rsplit('/', 1)[1]
    stage(tmp_path, key, entry.id.encode())
    result = build(tmp_path, entry.id + '=' + key, template=wire)
    assert result.returncode == 0, result.stderr
    updated = read_manifest(tmp_path / 'catalog.json')
    assert updated.contracts == (contract,)
    assert next(item for item in updated.components if item.id == entry.id).url == BASE + '/' + key
    assert engine + '/' + (variant or 'auto') in result.stdout


def test_mirroring_a_wheel_moves_its_embedded_terms_only_for_matching_bytes(tmp_path):
    template = json.loads((ROOT / 'assets/managed-comfyui-candidate.json').read_bytes())
    wheel = next(c for c in template['components'] if c['id'] == 'comfyui-wheel-gguf')
    key = 'integration-wheels/' + wheel['url'].rsplit('/', 1)[1]
    blob = stage(tmp_path, key, b'inert reviewed wheel')
    wheel.update(sha256=hashlib.sha256(blob.read_bytes()).hexdigest(), sizeBytes=blob.stat().st_size)
    mapping = wheel['id'] + '=' + key
    result = build(tmp_path, mapping, template=template)
    assert result.returncode == 0, result.stderr
    path = tmp_path / 'catalog.json'
    before = path.read_bytes()
    updated = read_manifest(path)
    item = next(c for c in updated.components if c.id == wheel['id'])
    assert item.url == item.license_url == BASE + '/' + key
    contract = template['contracts'][0]
    terms = next(t for t in contract['licenses'] if t['terms_file']['component_id'] == item.id)
    terms['url'] = item.url
    assert json.loads(before)['contracts'] == [contract]
    terms['url'] = wheel['url']
    blob.write_bytes(b'altered wheel bytes!')
    assert build(tmp_path, mapping, template=template).returncode != 0
    assert path.read_bytes() == before


def test_schema_four_keeps_bootstrap_contracts_and_refuses_changed_pins(tmp_path):
    _, manifest, wire = catalog()
    entry = next(item for item in manifest.components if item.role == 'package')
    stage(tmp_path, 'staged.whl', b'wrong content')
    out = tmp_path / 'catalog.json'
    out.write_bytes(b'previous catalog')
    result = build(tmp_path, entry.id + '=staged.whl', template=wire)
    assert result.returncode != 0 and out.read_bytes() == b'previous catalog'
    assert 'Traceback' not in result.stderr


@pytest.mark.parametrize('base', [
    'http://downloads.example.com', 'https://me:secret@downloads.example.com',
    'https://downloads.example.com?key=secret', 'https://downloads.example.com#secret',
    'https://downloads.example.com:9999', 'https://downloads.example.com/../bad',
    'https://downloads.example.com/%2e%2e', 'https://broken domain', 'https://',
])
def test_reject_untrusted_base_before_writing_or_logging_credentials(tmp_path, base):
    stage(tmp_path, 'gpu.zip')
    result = build(tmp_path, 'sd-cli:vulkan=gpu.zip', base=base)
    assert result.returncode != 0
    assert not (tmp_path / 'catalog.json').exists()
    assert 'secret' not in result.stderr + result.stdout and 'Traceback' not in result.stderr


@pytest.mark.parametrize('bad', [
    ('missing-id=gpu.zip',), ('sd-cli:vulkan=../outside.zip',), ('models[0]=/gpu.zip',),
    ('models[0]=C:/models/blob',), ('models[0]=file.zip?key=secret',), ('invalid',),
    ('sd-cli:vulkan=gpu.zip', 'sd-cli:vulkan=other.zip'), ('models[0]=missing',),
    ('sd-cli:vulkan=gpu.zip', 'models[0]=gpu.zip'), ('sd-cli:vulkan=empty.zip',),
])
def test_bad_mapping_does_not_publish_or_overwrite_existing_output(tmp_path, bad):
    (tmp_path / 'outside.zip').write_bytes(b'private')
    stage(tmp_path, 'gpu.zip')
    stage(tmp_path, 'other.zip')
    stage(tmp_path, 'empty.zip', b'')
    out = tmp_path / 'catalog.json'
    out.write_bytes(b'previous catalog')
    result = build(tmp_path, *bad)
    assert result.returncode != 0 and out.read_bytes() == b'previous catalog'
    assert 'secret' not in result.stderr + result.stdout and 'Traceback' not in result.stderr


def test_rejects_hardlinked_artifact_and_output_collision(tmp_path):
    path = stage(tmp_path, 'gpu.zip')
    original = path.read_bytes()
    result = build(tmp_path, 'sd-cli:vulkan=gpu.zip', output=path)
    assert result.returncode != 0 and path.read_bytes() == original
    (tmp_path / 'elsewhere.zip').hardlink_to(path)
    result = build(tmp_path, 'sd-cli:vulkan=gpu.zip')
    assert result.returncode != 0 and not (tmp_path / 'catalog.json').exists()


def test_output_cannot_alias_a_staged_object(tmp_path):
    path = stage(tmp_path, 'gpu.zip')
    original = path.read_bytes()
    (path.parent / 'nested').mkdir()
    alias = path.parent / 'nested' / '..' / path.name
    result = build(tmp_path, 'sd-cli:vulkan=gpu.zip', output=alias)
    assert result.returncode != 0 and path.read_bytes() == original


def test_cli_does_not_echo_unexpected_credentials(tmp_path):
    result = subprocess.run([sys.executable, str(SCRIPT), '--stage-dir', str(tmp_path),
                             '--base-url', BASE, '--map', 'sd-cli:vulkan=gpu.zip',
                             '--output', 'out.json', '--access-key', 'fixture-secret'],
                            cwd=tmp_path, capture_output=True, text=True, timeout=20)
    assert result.returncode != 0 and 'fixture-secret' not in result.stderr
