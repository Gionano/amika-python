"""Semantic catalog identities remain metadata-only and preserve legacy reviews."""

from dataclasses import asdict, replace
import json
from pathlib import Path

import pytest

from amika.setup.engine_contract import (ContractFile, ContractLicense, EngineContractError,
                                         contract_digest, contract_to_wire)
from amika.setup.engine_hardware import EngineHardware
from amika.setup.engine_manifest import (
    AMIKA_LICENSE_RESOURCE, BGE_SERVICE_RESOURCE, EngineManifestError, canonical_digest,
    load_default_manifest, make_manifest, parse_manifest, read_manifest,
)
from amika.setup.engine_plan import (
    EnginePlanError, LicenseAcceptance, admit_plan, build_engine_plan, plan_from_wire,
    plan_summary, plan_to_wire,
)
from test_engine_contract import fixture_contract


def component_wire(item):
    return {'id': item.id, 'name': item.name, 'url': item.url, 'sha256': item.sha256,
            'sizeBytes': item.size_bytes, 'licenseName': item.license_name,
            'licenseUrl': item.license_url, 'kind': item.kind, 'destination': item.destination,
            'required': item.required, 'engines': list(item.engines), 'role': item.role,
            'when': {'os': item.when_os, 'gpuVendor': item.when_gpu}, 'variant': item.variant,
            'version': item.version, 'commit': item.commit}


def catalog(engine='bge', variant='cpu'):
    contract, components = fixture_contract(engine, variant)
    manifest = make_manifest(components, schema_version=4, contracts=(contract,))
    wire = {'schemaVersion': 4, 'components': [component_wire(item) for item in components],
            'contracts': [contract_to_wire(contract)]}
    return contract, manifest, wire


@pytest.mark.parametrize('engine,variant', [('bge', 'cpu'), ('bge', 'cu128'), ('comfyui', '')])
def test_semantic_manifest_and_plan_roundtrip_bind_exact_contract(engine, variant):
    contract, manifest, wire = catalog(engine, variant)
    assert parse_manifest(json.loads(json.dumps(wire))) == manifest
    hardware = EngineHardware(gpu_vendor='nvidia' if variant == 'cu128' else 'any',
                              free_bytes=10**12)
    plan = build_engine_plan(manifest, engine, hardware, variant=variant)
    assert plan.bootstrap_contract == contract
    assert plan_summary(plan)['bootstrap_contract_digest'] == contract_digest(contract)
    assert plan_from_wire(json.loads(json.dumps(plan_to_wire(plan)))) == plan
    assert not plan.ready
    code = 'MEMORY_BOOTSTRAP_UNAVAILABLE' if engine == 'bge' else 'COMFYUI_BOOTSTRAP_UNAVAILABLE'
    assert code in plan.blockers
    with pytest.raises(EnginePlanError):
        admit_plan(plan, LicenseAcceptance(plan.digest, tuple(item.key for item in plan.licenses), True))


def test_contract_changes_retire_manifest_and_reviewed_plan_identity():
    contract, manifest, _ = catalog()
    changed = replace(contract, python=replace(contract.python,
        marker_environment=tuple((key, '11' if key == 'platform_release' else
                                  '10.0.22631' if key == 'platform_version' else value)
                                 for key, value in contract.python.marker_environment)))
    newer = make_manifest(manifest.components, schema_version=4, contracts=(changed,))
    first = build_engine_plan(manifest, 'bge', EngineHardware(free_bytes=10**12), 'cpu')
    second = build_engine_plan(newer, 'bge', first.hardware, 'cpu')
    assert manifest.digest != newer.digest and first.digest != second.digest
    assert first.bootstrap_contract == contract and second.bootstrap_contract == changed
    with pytest.raises(EnginePlanError, match='PLAN_CHANGED'):
        admit_plan(second, LicenseAcceptance(first.digest, (), True))


@pytest.mark.parametrize('mutation', [
    lambda wire: wire['bootstrap_contract']['python'].update(abi_tag='cp312'),
    lambda wire: wire['bootstrap_contract']['model'].update(revision='main'),
    lambda wire: wire['bootstrap_contract'].update(source_component_ids=[]),
    lambda wire: wire.update(bootstrap_contract=None),
])
def test_malformed_or_ownerless_contract_snapshot_is_rejected(mutation):
    _, manifest, _ = catalog()
    plan = build_engine_plan(manifest, 'bge', EngineHardware(free_bytes=10**12), 'cpu')
    wire = json.loads(json.dumps(plan_to_wire(plan)))
    mutation(wire)
    with pytest.raises(EnginePlanError, match='INVALID_PLAN_SNAPSHOT'):
        plan_from_wire(wire)


def test_rehashed_contract_review_still_cannot_remove_bootstrap_blocker():
    _, manifest, _ = catalog()
    plan = build_engine_plan(manifest, 'bge', EngineHardware(free_bytes=10**12), 'cpu')
    wire = plan_to_wire(plan)
    wire['blockers'] = ()
    content = dict(wire)
    content.pop('digest')
    wire['digest'] = canonical_digest(content)
    with pytest.raises(EnginePlanError, match='INVALID_PLAN_SNAPSHOT'):
        plan_from_wire(wire)


def test_default_comfyui_mirror_preserves_reviewed_source_and_contract_identities():
    upstream = read_manifest(Path(__file__).resolve().parents[1] / 'assets/managed-comfyui-candidate.json')
    default = load_default_manifest()
    sources = {c.id: c for c in default.components if 'comfyui' in c.engines}
    assert set(sources) == {c.id for c in upstream.components}
    for original in upstream.components:
        item = sources[original.id]
        expected = replace(original, url=item.url)
        if item.id in ('models[0]', 'models[1]'):
            expected = replace(expected, engines=('comfyui', 'sdcpp'))
        if original.id in ('comfyui-wheel-gguf', 'comfyui-wheel-protobuf'):
            expected = replace(expected, license_url=item.url)
        assert item == expected
    contract, = upstream.contracts
    wheel_ids = {wheel.component_id for wheel in contract.wheels}
    licenses = tuple(replace(terms, url=sources[terms.terms_file.component_id].url)
                     if terms.terms_file.component_id in wheel_ids else terms for terms in contract.licenses)
    assert default.contracts == (replace(contract, licenses=licenses),)


def test_legacy_sd_plan_wire_and_digest_remain_exact_without_contract():
    manifest = load_default_manifest()
    plan = build_engine_plan(manifest, 'sdcpp', EngineHardware(free_bytes=10**12), 'vulkan')
    legacy = asdict(plan)
    legacy.pop('bootstrap_contract')
    legacy.pop('local_model_ids')
    legacy.pop('cached_component_ids')
    content = dict(legacy)
    content.pop('digest')
    assert plan.digest == canonical_digest(content)
    assert plan_to_wire(plan) == legacy
    assert 'cached_component_ids' not in plan_to_wire(plan)
    assert plan_from_wire(json.loads(json.dumps(legacy))) == plan
    assert 'bootstrap_contract_digest' not in plan_summary(plan)


def test_schema_four_requires_semantic_contracts_and_unique_engine_variant():
    contract, manifest, wire = catalog()
    with pytest.raises(EngineManifestError, match='MISSING_BOOTSTRAP_CONTRACT'):
        make_manifest(manifest.components, schema_version=4)
    with pytest.raises(EngineManifestError, match='DUPLICATE_BOOTSTRAP_CONTRACT'):
        make_manifest(manifest.components, schema_version=4, contracts=(contract, contract))
    wire['schemaVersion'] = 3
    with pytest.raises(EngineManifestError, match='BOOTSTRAP_CONTRACT_SCHEMA_REQUIRED'):
        parse_manifest(wire)
    wire['schemaVersion'] = 4
    wire['contracts'] = None
    with pytest.raises(EngineManifestError, match='INVALID_BOOTSTRAP_CONTRACTS'):
        parse_manifest(wire)


def test_mutated_manifest_cannot_drop_a_bound_contract_and_keep_digest():
    _, manifest, _ = catalog()
    with pytest.raises(EngineManifestError, match='MISSING_BOOTSTRAP_CONTRACT'):
        build_engine_plan(replace(manifest, contracts=()), 'bge',
                          EngineHardware(free_bytes=10**12), 'cpu')


def bundled_catalog_fixture(service_sha256='1' * 64, service_size=24,
                            terms_sha256='2' * 64, terms_size=42):
    contract, components = fixture_contract()
    service = next(item for item in components if item.id == 'service')
    service = replace(service, url=BGE_SERVICE_RESOURCE, kind='authored_resource',
                      sha256=service_sha256, size_bytes=service_size, license_name='Amika MIT',
                      license_url=AMIKA_LICENSE_RESOURCE)
    terms = replace(service, id='amika-license', name='Amika license', url=AMIKA_LICENSE_RESOURCE,
                    destination='licenses/amika.txt', role='license', sha256=terms_sha256,
                    size_bytes=terms_size)
    license = ContractLicense('amika', terms.license_name, terms.license_url,
                              ContractFile(terms.destination, terms.sha256, terms.size_bytes, terms.id))
    script = ContractFile(service.destination, service.sha256, service.size_bytes, service.id)
    contract = replace(contract, licenses=(*contract.licenses, license),
                       service=replace(contract.service, script=script),
                       source_component_ids=tuple(sorted((*contract.source_component_ids, terms.id))))
    return contract, (*[item for item in components if item.id != service.id], service, terms)


def test_bundled_service_and_terms_bind_review_without_counting_as_downloads():
    contract, components = bundled_catalog_fixture()
    manifest = parse_manifest({'schemaVersion': 4, 'components': list(map(component_wire, components)),
                               'contracts': [contract_to_wire(contract)]})
    plan = build_engine_plan(manifest, 'bge', EngineHardware(free_bytes=10**12), 'cpu')
    assert plan.download_bytes == sum(item.size_bytes for item in components[:-2])
    assert plan.bootstrap_contract == contract
    assert plan_from_wire(json.loads(json.dumps(plan_to_wire(plan)))) == plan
    assert plan.blockers == ('MEMORY_BOOTSTRAP_UNAVAILABLE',)
    assert any(item.name == 'Amika MIT' for item in plan.licenses)
    changed, newer_components = bundled_catalog_fixture(service_sha256='f' * 64)
    newer = make_manifest(newer_components, schema_version=4, contracts=(changed,))
    assert build_engine_plan(newer, 'bge', plan.hardware, 'cpu').digest != plan.digest


@pytest.mark.parametrize('field,value', [
    ('url', 'amika-resource:environment-verifier'),
    ('url', 'amika-resource:bge-service?other'),
    ('url', 'https://example.invalid/v1/service.py'),
    ('kind', 'fixture'), ('destination', 'service/other.py'), ('engines', ('comfyui',)),
    ('role', 'package'), ('required', False), ('size_bytes', 1024 * 1024 + 1),
])
def test_bundled_source_cannot_resolve_an_arbitrary_catalog_location(field, value):
    contract, (*before, service, terms) = bundled_catalog_fixture()
    with pytest.raises(EngineManifestError):
        make_manifest((*before, replace(service, **{field: value}), terms), schema_version=4,
                      contracts=(contract,))


def test_bundled_source_requires_semantic_schema_and_the_matching_terms():
    contract, components = bundled_catalog_fixture()
    with pytest.raises(EngineManifestError, match='BOOTSTRAP_CONTRACT_SCHEMA_REQUIRED'):
        make_manifest(components)
    with pytest.raises(EngineContractError, match='BUNDLED_BGE_SERVICE_LICENSE_REQUIRED'):
        make_manifest(components, schema_version=4,
                      contracts=(replace(contract, licenses=contract.licenses[:-1]),))
    with pytest.raises(EngineContractError, match='RAW_CONTRACT_SOURCE_IDENTITY_MISMATCH'):
        make_manifest((*components[:-1], replace(components[-1], sha256='3' * 64)),
                      schema_version=4, contracts=(contract,))
