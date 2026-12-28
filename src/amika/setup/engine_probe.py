"""Native optional-engine fixture probe with exclusive repository-local output."""

from concurrent.futures import ThreadPoolExecutor
import base64
from copy import deepcopy
import csv
from dataclasses import replace
import hashlib
from io import BytesIO, StringIO
import json
import os
from pathlib import Path
from threading import Event, get_ident
import time
import zipfile

import httpx
from PySide6.QtWidgets import QApplication

from amika.avatar.physics import _pin_cache
from amika.conversation.probe import _selection
from amika.core.paths import AppPaths
from amika.ui.engine_settings_window import EngineSettingsWindow
from amika.ui.probe_cleanup import dispose_probe_roots
from .engine_download import EngineDownloader
from .engine_archive import EngineArchiveExtractor
from .engine_hardware import EngineHardware
from .engine_install import EngineInstaller
from .engine_manifest import AMIKA_LICENSE_RESOURCE, BGE_SERVICE_RESOURCE, EngineComponent, make_manifest
from .engine_plan import LicenseAcceptance, build_engine_plan, plan_to_wire
from .engine_process import CommandResult, EngineProcessError
from .engine_resources import read_bundled_component, resource_identity
from .engine_runtime import EngineSettingsRuntime, EngineSettingsRuntimeError
from .engine_store import (CHUNK_BYTES, EngineInstallError, EngineInstallStore,
                          file_record, read_json)
from .engine_contract import (ContractFile, ContractLicense, CPythonIdentity,
    EngineBootstrapContract, ModelContract, ServiceContract, WheelDistribution,
    contract_digest, contract_to_wire, validate_contract)
from .engine_plan import EnginePlanError
from .engine_wheels import (DistributionDescriptor, WheelSpec, WheelValidationError,
                           admit_wheel, validate_descriptor_closure)
from .engine_environment import (EnvironmentInput, EnvironmentError,
    admit_environment, derive_environment_recipe, materialize_environment)
from .engine_bootstrap import EngineBootstrapError, verification_request
from .engine_bge_launch import launch_verified_bge


_CHECKS = (
    'opening_has_no_download_or_hardware_work',
    'native_plan_binds_exact_files_and_licenses',
    'download_consent_is_required', 'every_license_is_required',
    'interrupted_download_has_no_installation_success',
    'explicit_recovery_has_no_download_replay',
    'verified_resume_preserves_partial_identity',
    'native_install_has_exact_receipt',
    'same_size_tamper_rejected_without_deletion',
    'explicit_inspection_after_restore',
    'bge_requires_separate_managed_catalog',
    'cancelled_plan_retains_actual_worker',
    'late_cancelled_plan_cannot_enable_install',
    'installation_and_hardware_io_off_gui',
    'seven_independent_source_proof_admitted',
    'seven_rewritten_receipt_rejected_by_source',
    'seven_extractor_source_pin_required',
    'seven_cancelled_proof_never_admitted',
    'seven_process_owner_retained_before_admission',
    'seven_proof_cleanup_preserves_unknown_bytes',
    'restart_review_available_after_dead_lock',
    'restart_pending_digest_preserved',
    'restart_selected_digest_preserved',
    'restart_recovery_preserves_unknown_bytes',
    'restart_live_unknown_locks_preserved',
    'restart_recovery_does_not_replay_installation',
    'semantic_contract_digest_binds_manifest_and_plan',
    'semantic_complete_catalog_cannot_bootstrap_or_replay',
    'semantic_wheel_bytes_and_dependency_closure_admitted',
    'semantic_outer_and_payload_hash_tampering_rejected',
    'semantic_incompatible_windows_cpython_tags_rejected',
    'semantic_active_transitive_and_extra_dependencies_required',
    'semantic_bundled_service_and_terms_verified',
    'data_metadata25_dynamic_repeated_requirements_admitted',
    'data_safe_wheel_members_and_record_hashes_admitted',
    'data_executable_payloads_and_import_hooks_rejected',
    'data_runtime_files_and_relocated_record_projection_match',
    'data_schema2_request_binds_original_python_zip_and_partition',
    'data_unknown_and_tampered_runtime_bytes_preserved',
    'data_copy_receipt_cannot_start_bge',
    'all_http_owners_closed', 'all_workers_stopped',
    'native_roots_disposed', 'report_has_no_private_values',
)


def _fixture():
    archive = BytesIO()
    with zipfile.ZipFile(archive, 'w', compression=zipfile.ZIP_STORED) as output:
        entry = zipfile.ZipInfo('sd-cli.exe', (2020, 1, 1, 0, 0, 0))
        entry.external_attr = 0o100600 << 16
        output.writestr(entry, b'Synthetic fixture executable; never launched.')
    payloads = {
        'runtime.zip': archive.getvalue(),
        'diffusion.safetensors': b'D' * (CHUNK_BYTES + 32),
        'vae.safetensors': b'fixture-vae',
        'text-encoder.safetensors': b'fixture-text-encoder',
    }
    components = []
    roles = ('runtime', 'diffusion', 'vae', 'text_encoder')
    for (name, payload), role in zip(payloads.items(), roles):
        components.append(EngineComponent(
            id='fixture-' + role.replace('_', '-'), name='Fixture ' + role,
            url='https://engine-fixture.invalid/' + name,
            sha256=hashlib.sha256(payload).hexdigest(), size_bytes=len(payload),
            license_name='Fixture license', license_url='https://engine-license.invalid/review',
            kind='zip' if role == 'runtime' else 'safetensors',
            destination='engines/sdcpp' if role == 'runtime' else 'models/' + name,
            required=True, engines=('sdcpp',), role=role,
            variant='vulkan' if role == 'runtime' else '',
            version='fixture-1',
        ))
    return make_manifest(tuple(components)), payloads


def _wheel_fixture(name, *, requirements=(), extras=(), tag='py3-none-any',
                   payload=None, record_override=None, metadata_version='2.3',
                   dynamic=(), additions=()):
    """Build inert wheel bytes with independently hashed metadata and RECORD."""
    normalized, version = name.replace('-', '_'), '1.0.0'
    root = f'{normalized}-{version}.dist-info'
    metadata = (f'Metadata-Version: {metadata_version}\n' + f'Name: {name}\nVersion: {version}\n'
        + 'Requires-Python: >=3.11,<3.12\n'
        + ''.join(f'Requires-Dist: {value}\n' for value in requirements)
        + ''.join(f'Provides-Extra: {value}\n' for value in extras)
        + ''.join(f'Dynamic: {value}\n' for value in dynamic)
        + '\nInert catalog fixture.\n').encode()
    wheel = ('Wheel-Version: 1.0\nRoot-Is-Purelib: true\n' + f'Tag: {tag}\n\n').encode()
    files = {normalized + '/catalog-marker.txt': payload or b'Inert wheel payload.\n',
             root + '/METADATA': metadata, root + '/WHEEL': wheel}
    files.update(additions)
    rows = [[path, 'sha256=' + base64.urlsafe_b64encode(hashlib.sha256(value).digest())
             .decode().rstrip('='), str(len(value))] for path, value in files.items()]
    rows.append([root + '/RECORD', '', ''])
    output = StringIO(newline='')
    csv.writer(output, lineterminator='\n').writerows(rows)
    record = record_override if record_override is not None else output.getvalue().encode()
    files[root + '/RECORD'] = record
    raw = _inert_zip(files)
    def sha(value):
        return hashlib.sha256(value).hexdigest()
    spec = WheelSpec(f'{normalized}-{version}-{tag}.whl', sha(raw), len(raw), name, version,
                     sha(metadata), sha(wheel), sha(record))
    return raw, spec, record


def _inert_zip(files):
    output = BytesIO()
    with zipfile.ZipFile(output, 'w', compression=zipfile.ZIP_STORED) as archive:
        for path, value in files.items():
            entry = zipfile.ZipInfo(path, (2020, 1, 1, 0, 0, 0))
            entry.create_system = 3
            entry.external_attr = 0o100600 << 16
            archive.writestr(entry, value)
    return output.getvalue()


def _semantic_contract_fixture():
    """Create a complete inert BGE catalog; no interpreter or service is run."""
    components, wheels = [], []
    license_name, license_url = 'Fixture license', 'https://engine-license.invalid/review'
    def sha(value):
        return hashlib.sha256(value).hexdigest()

    def source(identifier, destination, role, filename, payload, kind='fixture', commit=''):
        component = EngineComponent(identifier, 'Inert ' + identifier,
            'https://engine-fixture.invalid/' + filename, sha(payload), len(payload),
            license_name, license_url, kind, destination, True, ('bge',), role,
            variant='cpu', version='fixture-1', commit=commit)
        components.append(component)
        return component

    def file(path, identifier, payload):
        return ContractFile(path, sha(payload), len(payload), identifier)

    python_files = {'python/python.exe': b'Inert CPython executable fixture.',
                    'python/Lib/os.py': b'Inert stdlib metadata fixture.',
                    'python/Lib/venv/__init__.py': b'Inert venv metadata fixture.',
                    'python/python311.dll': b'Inert native metadata fixture.',
                    'catalog/fixture.txt': b'Inert distribution marker.'}
    source('python', 'runtime/bge', 'interpreter', 'cpython-fixture.zip', _inert_zip(python_files), 'zip')
    python = CPythonIdentity('python', '3.11.9', 'cpython', 'cp311', 'win_amd64', 'full_venv',
        file('runtime/bge/python/python.exe', 'python', python_files['python/python.exe']),
        tuple(file('runtime/bge/' + path, 'python', python_files[path]) for path in
              ('python/Lib/os.py', 'python/Lib/venv/__init__.py')),
        (file('runtime/bge/python/python311.dll', 'python', python_files['python/python311.dll']),),
        tuple(sorted({'implementation_name': 'cpython', 'implementation_version': '3.11.9',
            'os_name': 'nt', 'platform_machine': 'AMD64', 'platform_python_implementation': 'CPython',
            'platform_release': '10', 'platform_system': 'Windows', 'platform_version': '10.0.19041',
            'python_full_version': '3.11.9', 'python_version': '3.11', 'sys_platform': 'win32'}.items())))
    terms = b'Inert fixture license terms.'
    source('license', 'licenses/fixture.txt', 'service', 'fixture.txt', terms)
    license = ContractLicense('fixture', license_name, license_url,
                              file('licenses/fixture.txt', 'license', terms))
    names = ('huggingface-hub', 'pip', 'safetensors', 'sentencepiece', 'tokenizers', 'torch', 'transformers')
    for name in names:
        raw, spec, _ = _wheel_fixture(name)
        identifier = 'wheel-' + name
        source(identifier, 'wheels/' + spec.filename, 'package', spec.filename, raw, 'wheel')
        wheels.append(WheelDistribution(name, '1.0.0', identifier, spec.filename,
            spec.metadata_sha256, spec.wheel_metadata_sha256, spec.record_sha256,
            '>=3.11,<3.12', (), (), ('py3-none-any',), (), (), ('fixture',)))
    model_files = []
    for name in ('config.json', 'tokenizer.json', 'tokenizer_config.json', 'model.safetensors'):
        identifier, path = 'model-' + name.replace('.', '-'), 'models/bge/' + name
        payload = b'{}' if name.endswith('.json') else b'Inert model weights fixture.'
        source(identifier, path, 'embedding', name, payload, commit='a' * 40)
        model_files.append(file(path, identifier, payload))
    script = b'Inert BGE service metadata fixture; never executed.'
    source('service', 'service/bge.py', 'service', 'bge.py', script)
    model = ModelContract('BAAI/bge-m3', 'bge-m3-d768', 768, 'a' * 40, tuple(model_files), None, ())
    service = ServiceContract('service', 'python', file('service/bge.py', 'service', script),
        'bge_loopback_v1', '127.0.0.1', 'bge-m3-d768', 768, None, '', (), (),
        tuple(sorted(('huggingface_hub', 'safetensors', 'sentencepiece', 'tokenizers', 'torch',
                      'transformers'))), ())
    contract = EngineBootstrapContract(1, 'bge', 'cpu', tuple(sorted(c.id for c in components)),
        python, tuple(wheels), tuple(name + '==1.0.0' for name in names), ('pip',),
        (license,), model, service)
    return contract, tuple(components)


def _with_bundled_bge_service(contract, components):
    service_component = next(item for item in components if item.id == contract.service.component_id)
    service_identity = resource_identity('bge-service')
    terms_identity = resource_identity('amika-license')
    bundled_service = replace(service_component, url=BGE_SERVICE_RESOURCE, kind='authored_resource',
        sha256=service_identity.sha256, size_bytes=service_identity.size_bytes,
        license_name='Amika MIT', license_url=AMIKA_LICENSE_RESOURCE)
    bundled_terms = replace(bundled_service, id='amika-license', name='Amika license',
        url=AMIKA_LICENSE_RESOURCE, role='license', destination='licenses/amika.txt',
        sha256=terms_identity.sha256, size_bytes=terms_identity.size_bytes)
    terms = ContractLicense('amika', bundled_terms.license_name, bundled_terms.license_url,
        ContractFile(bundled_terms.destination, bundled_terms.sha256,
                     bundled_terms.size_bytes, bundled_terms.id))
    script = ContractFile(bundled_service.destination, bundled_service.sha256,
                          bundled_service.size_bytes, bundled_service.id)
    contract = replace(contract, licenses=(*contract.licenses, terms),
        service=replace(contract.service, script=script),
        source_component_ids=tuple(sorted((*contract.source_component_ids, bundled_terms.id))))
    components = tuple(bundled_service if item == service_component else item
                       for item in components) + (bundled_terms,)
    return contract, components


def _run_semantic_catalog(data_root, threads):
    """Read explicit inert wheels and catalog metadata; never bootstrap anything."""
    if (not Path(data_root).is_absolute() or Path(data_root).exists()
            or not Path(data_root).is_relative_to(Path.cwd().resolve() / '.local')):
        raise ValueError('Semantic fixtures require fresh repository-local data.')
    threads.append(get_ident())
    checks = {name: False for name in _CHECKS if name.startswith('semantic_')}
    contract, components = _semantic_contract_fixture()
    validate_contract(contract, components)
    manifest = make_manifest(components, schema_version=4, contracts=(contract,))
    hardware = EngineHardware(gpu_vendor='any', free_bytes=1 << 40)
    plan = build_engine_plan(manifest, 'bge', hardware, variant='cpu')
    changed_file = replace(contract.python.stdlib_files[0], sha256='f' * 64)
    changed_contract = replace(contract, python=replace(contract.python,
        stdlib_files=(changed_file, *contract.python.stdlib_files[1:])))
    changed_manifest = make_manifest(components, schema_version=4, contracts=(changed_contract,))
    changed_plan = build_engine_plan(changed_manifest, 'bge', hardware, variant='cpu')
    checks['semantic_contract_digest_binds_manifest_and_plan'] = (
        manifest.digest != changed_manifest.digest and plan.digest != changed_plan.digest
        and contract_digest(contract) != contract_digest(changed_contract)
        and plan_to_wire(plan)['bootstrap_contract'] == contract_to_wire(contract)
        and 'MEMORY_BOOTSTRAP_UNAVAILABLE' in plan.blockers and not plan.ready)

    class NoDownload:
        calls = 0

        def download(self, *args, **kwargs):
            self.calls += 1
            raise RuntimeError('Semantic catalog must never replay a download.')

    downloader = NoDownload()
    store = EngineInstallStore(data_root)
    installer = EngineInstaller(store, downloader=downloader, disk_probe=lambda _: 1 << 40)
    blocked = False
    try:
        installer.install(plan, LicenseAcceptance(plan.digest, tuple(item.key for item in plan.licenses), True),
                          download_consent=True)
    except EnginePlanError as error:
        blocked = error.code == 'MEMORY_BOOTSTRAP_UNAVAILABLE'
    recovered = installer.recover(plan)
    checks['semantic_complete_catalog_cannot_bootstrap_or_replay'] = (
        blocked and recovered is None and not downloader.calls
        and plan.blockers == ('MEMORY_BOOTSTRAP_UNAVAILABLE',)
        and not store.path('selected-bge.json').exists())

    service_component = next(item for item in components if item.id == contract.service.component_id)
    bundled_contract, bundled_components = _with_bundled_bge_service(contract, components)
    bundled_service = next(item for item in bundled_components if item.url == BGE_SERVICE_RESOURCE)
    bundled_terms = next(item for item in bundled_components if item.url == AMIKA_LICENSE_RESOURCE)
    bundled_manifest = make_manifest(bundled_components, schema_version=4,
                                    contracts=(bundled_contract,))
    bundled_plan = build_engine_plan(bundled_manifest, 'bge', hardware, variant='cpu')
    checks['semantic_bundled_service_and_terms_verified'] = (
        bundled_plan.blockers == plan.blockers
        and bundled_plan.download_bytes == plan.download_bytes - service_component.size_bytes
        and hashlib.sha256(read_bundled_component(bundled_service)).hexdigest()
        == bundled_contract.service.script.sha256
        and hashlib.sha256(read_bundled_component(bundled_terms)).hexdigest()
        == bundled_contract.licenses[-1].terms_file.sha256)

    def write_wheel(name, **kwargs):
        raw, spec, record = _wheel_fixture(name, **kwargs)
        path = data_root / spec.filename
        path.write_bytes(raw)
        return path, spec, record

    alpha_path, alpha_spec, alpha_record = write_wheel('alpha', requirements=('beta[fast]==1.0.0',))
    beta_path, beta_spec, _ = write_wheel('beta', extras=('fast',),
        requirements=('gamma==1.0.0; extra == "fast" and sys_platform == "win32"',))
    gamma_path, gamma_spec, _ = write_wheel('gamma')
    admitted = tuple(admit_wheel(path, spec) for path, spec in
        ((alpha_path, alpha_spec), (beta_path, beta_spec), (gamma_path, gamma_spec)))
    descriptors = tuple(DistributionDescriptor(item.name, item.version, item.requires_python,
        item.requires_dist, dependencies, extras, item.provided_extras, item.tags)
        for item, dependencies, extras in zip(admitted, (('beta',), ('gamma',), ()), ((), ('fast',), ())))
    resolved = validate_descriptor_closure(descriptors, (), ('alpha==1.0.0',))
    checks['semantic_wheel_bytes_and_dependency_closure_admitted'] = (
        tuple(item.name for item in resolved) == ('alpha', 'beta', 'gamma')
        and all(len(item.files) == 4 for item in admitted)
        and resolved[1].extras == ('fast',) and resolved[1].dependencies == ('gamma',))
    original = alpha_path.read_bytes()
    alpha_path.write_bytes(b'X' * len(original))
    outer_rejected = False
    try:
        admit_wheel(alpha_path, alpha_spec)
    except WheelValidationError as error:
        outer_rejected = error.code == 'WHEEL_HASH_CHANGED'
    alpha_path.write_bytes(original)
    changed_raw, changed_spec, _ = _wheel_fixture('alpha', requirements=('beta[fast]==1.0.0',),
        payload=b'Changed inert bytes.\n', record_override=alpha_record)
    alpha_path.write_bytes(changed_raw)
    payload_rejected = False
    try:
        admit_wheel(alpha_path, changed_spec)
    except WheelValidationError as error:
        payload_rejected = error.code == 'WHEEL_RECORD'
    alpha_path.write_bytes(original)
    checks['semantic_outer_and_payload_hash_tampering_rejected'] = outer_rejected and payload_rejected
    rejected = []
    for tag in ('cp312-cp312-win_amd64', 'cp311-cp311-manylinux2014_x86_64'):
        path, spec, _ = write_wheel('incompatible', tag=tag)
        try:
            admit_wheel(path, spec)
        except WheelValidationError as error:
            rejected.append(error.code == 'WHEEL_TAG')
    checks['semantic_incompatible_windows_cpython_tags_rejected'] = len(rejected) == 2 and all(rejected)
    missing = []
    for selected in ((descriptors[0], descriptors[2]), descriptors[:2]):
        try:
            validate_descriptor_closure(selected, (), ('alpha==1.0.0',))
        except WheelValidationError as error:
            missing.append(error.code == 'WHEEL_DEPENDENCY_CLOSURE')
    checks['semantic_active_transitive_and_extra_dependencies_required'] = len(missing) == 2 and all(missing)
    return checks


def _data_environment_fixture(data_root):
    """Build an embedded copy fixture with inert import-origin marker bytes."""
    contract, components = _semantic_contract_fixture()
    by_id = {component.id: component for component in components}
    nested = _inert_zip({'encodings/__init__.py': b'Inert standard-library marker.',
                         'os.py': b'Inert standard-library marker.'})
    runtime = {'python.exe': b'Inert executable; never launched.',
               'python311.dll': b'Inert library; never loaded.', 'python311.zip': nested,
               'python311._pth': b'python311.zip\r\n.\r\n\r\n#import site\r\n',
               'LICENSE.txt': b'Inert source license marker.'}
    source_root = data_root / 'sources'
    source_root.mkdir()
    raw_python = _inert_zip(runtime)
    python_path = source_root / 'embedded.blob'
    python_path.write_bytes(raw_python)
    destination = 'runtime/bge/python'
    by_id['python'] = replace(by_id['python'], destination=destination,
        sha256=hashlib.sha256(raw_python).hexdigest(), size_bytes=len(raw_python))

    def python_file(name):
        raw = runtime[name]
        return ContractFile(destination + '/' + name, hashlib.sha256(raw).hexdigest(), len(raw), 'python')

    python = replace(contract.python, environment_strategy='offline_embedded',
        executable=python_file('python.exe'),
        stdlib_files=(python_file('python311.zip'), python_file('python311._pth')),
        native_files=(python_file('python311.dll'),))
    data_members = (('torch-1.0.0.data/data/share/man/man1/isympy.1', b'Inert manual bytes.\n'),
                    ('torch-1.0.0.data/data/share/amika/schema.json', b'{"fixture": true}\n'))
    distributions, inputs = [], [EnvironmentInput('python', python_path)]
    for descriptor in contract.wheels:
        normalized = descriptor.name.replace('-', '_')
        # Deliberately not executable Python. The request binds an import origin,
        # but this probe neither imports these markers nor runs the verifier.
        additions = ((normalized + '/__init__.py', b'Inert import-origin marker; never executed.\n'),)
        if descriptor.name == 'torch':
            additions += data_members
        raw, spec, _ = _wheel_fixture(descriptor.name, metadata_version='2.5',
                                     dynamic=('Summary',), additions=additions)
        path = source_root / spec.filename
        path.write_bytes(raw)
        component = by_id[descriptor.component_id]
        by_id[component.id] = replace(component, sha256=spec.sha256, size_bytes=spec.size_bytes)
        distributions.append(replace(descriptor, metadata_sha256=spec.metadata_sha256,
            wheel_metadata_sha256=spec.wheel_metadata_sha256, record_sha256=spec.record_sha256))
        inputs.append(EnvironmentInput(component.id, path))
    contract = replace(contract, python=python, wheels=tuple(distributions))
    return contract, tuple(by_id[item.id] for item in components), tuple(inputs), data_members


def _cleanup_data_fixture(owner):
    """Retry the original fixture owner briefly; refusal still retains ownership."""
    deadline = time.monotonic() + 10
    while not owner.retry_cleanup():
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise EngineInstallError('data_fixture_cleanup', retained_owners=(owner,))
        time.sleep(min(.01, remaining))


def _run_data_projection(data_root, threads):
    """Prove only inert wheel/copy/request bytes; optional execution stays false."""
    data_root = Path(data_root)
    if (not data_root.is_absolute() or data_root.exists()
            or '..' in data_root.parts
            or not data_root.is_relative_to(Path.cwd().resolve() / '.local')):
        raise ValueError('Data fixtures require fresh repository-local storage.')
    threads.append(get_ident())
    data_root.mkdir()
    checks = {name: False for name in _CHECKS if name.startswith('data_')}

    def wheel(label, name='alpha', **kwargs):
        raw, spec, record = _wheel_fixture(name, **kwargs)
        path = data_root / (label + '.blob')
        path.write_bytes(raw)
        return path, spec, record

    requirements = ('beta==1.0.0', 'beta == 1.0.0')
    additions = (('alpha-1.0.0.data/data/share/man/man1/alpha.1', b'Inert manual bytes.\n'),
                 ('alpha-1.0.0.data/data/share/amika/schema.json', b'{"fixture": true}\n'))
    path, spec, original_record = wheel('metadata25', metadata_version='2.5',
        dynamic=('Requires-Dist', 'Summary'), requirements=requirements, additions=additions)
    admitted = admit_wheel(path, spec)
    beta_path, beta_spec, _ = wheel('dependency', name='beta')
    beta = admit_wheel(beta_path, beta_spec)
    descriptors = tuple(DistributionDescriptor(item.name, item.version, item.requires_python,
        item.requires_dist, dependencies, (), item.provided_extras, item.tags)
        for item, dependencies in ((admitted, ('beta',)), (beta, ())))
    resolved = validate_descriptor_closure(descriptors, (), ('alpha==1.0.0',))
    invalid, invalid_spec, _ = wheel('invalid-dynamic', metadata_version='2.5', dynamic=('Name',))
    identity_dynamic_rejected = False
    try:
        admit_wheel(invalid, invalid_spec)
    except WheelValidationError as error:
        identity_dynamic_rejected = error.code == 'WHEEL_METADATA'
    checks['data_metadata25_dynamic_repeated_requirements_admitted'] = (
        admitted.requires_dist == ('beta==1.0.0',) * 2 and identity_dynamic_rejected
        and tuple(item.name for item in resolved) == ('alpha', 'beta')
        and resolved[0].dependencies == ('beta',))
    members = {item.path: item for item in admitted.files}
    record_bound = all(members[name].sha256 == hashlib.sha256(raw).hexdigest()
                       and members[name].size_bytes == len(raw) for name, raw in additions)
    changed = ((additions[0][0], b'Changed inert manual bytes.\n'), additions[1])
    bad_path, bad_spec, _ = wheel('changed-data', metadata_version='2.5',
        dynamic=('Requires-Dist', 'Summary'), requirements=requirements,
        additions=changed, record_override=original_record)
    changed_record_rejected = False
    try:
        admit_wheel(bad_path, bad_spec)
    except WheelValidationError as error:
        changed_record_rejected = error.code == 'WHEEL_RECORD'
    checks['data_safe_wheel_members_and_record_hashes_admitted'] = (
        record_bound and len(members) == 6 and changed_record_rejected)
    rejected = []
    hostile = (('share/run.py', b'Inert marker.', 'WHEEL_MEMBER'),
               ('share/run.txt', b'MZInert marker.', 'WHEEL_MEMBER'),
               ('share/run.txt', b'#!Inert marker.', 'WHEEL_MEMBER'),
               ('share/hook.pth', b'Inert marker.', 'WHEEL_IMPORT_HOOK'),
               ('share/sitecustomize.txt', b'Inert marker.', 'WHEEL_IMPORT_HOOK'))
    for index, (relative, raw, code) in enumerate(hostile):
        bad_path, bad_spec, _ = wheel(f'hostile-{index}',
            additions=(('alpha-1.0.0.data/data/' + relative, raw),))
        try:
            admit_wheel(bad_path, bad_spec)
        except WheelValidationError as error:
            rejected.append(error.code == code)
    checks['data_executable_payloads_and_import_hooks_rejected'] = (
        len(rejected) == len(hostile) and all(rejected))

    contract, components, inputs, data_members = _data_environment_fixture(data_root)
    contract, components = _with_bundled_bge_service(contract, components)
    recipe = derive_environment_recipe(contract, components, inputs=inputs)
    torch = next(item for item in recipe.distributions if item.name == 'torch')
    record = next(item for item in recipe.files if item.path == torch.record_path)
    projected = {'runtime/' + member.split('.data/data/', 1)[1]: (member, raw)
                 for member, raw in data_members}
    rows = {row[0]: row[1:] for row in csv.reader(StringIO(record.derived_bytes.decode()))}
    materialized = materialize_environment(recipe, inputs, stage=data_root / 'stage',
                                          disk_probe=lambda _: 1 << 40)
    owner = materialized.owner
    try:
        receipt = admit_environment(recipe, materialized.root, inputs=inputs)
        work = data_root / 'copy-receipt-startup'
        try:
            launch_verified_bge(recipe, inputs, receipt, installation_root=data_root / 'model',
                                work_root=work, system_root=data_root / 'system')
        except EngineBootstrapError as error:
            checks['data_copy_receipt_cannot_start_bge'] = (
                error.code == 'verification_receipt_changed' and not error.retained_owners and not work.exists())
        projected_exact = True
        for name, (member, raw) in projected.items():
            file = next(item for item in recipe.files if item.path == name)
            row = '../runtime/' + name[len('runtime/'):]
            digest = base64.urlsafe_b64encode(hashlib.sha256(raw).digest()).decode().rstrip('=')
            projected_exact = projected_exact and (
                file.member == member and file.component_id == 'wheel-torch'
                and file.sha256 == hashlib.sha256(raw).hexdigest()
                and (materialized.root / name).read_bytes() == raw
                and rows.get(row) == ['sha256=' + digest, str(len(raw))])
        checks['data_runtime_files_and_relocated_record_projection_match'] = (
            projected_exact and tuple(sorted(projected)) == torch.data_paths
            and record.source_sha256 == torch.source_record_sha256
            and record.sha256 != record.source_sha256 and b'.data/data/' not in record.derived_bytes
            and (materialized.root / torch.record_path).read_bytes() == record.derived_bytes
            and receipt == materialized.receipt and not receipt.interpreter_verified and not receipt.activated)
        request = verification_request(recipe, contract, materialized.root,
            cache_root=data_root / 'cache', temp_root=data_root / 'temp', inputs=inputs)
        source = next(item for item in inputs if item.component_id == contract.python.component_id)
        baseline = set(request['recipe']['python_paths'])
        declared_data = {path for distribution in request['recipe']['distributions']
                         for path in distribution['data_paths']}
        source_required = False
        try:
            verification_request(recipe, contract, materialized.root,
                cache_root=data_root / 'cache', temp_root=data_root / 'temp')
        except EngineBootstrapError as error:
            source_required = error.code == 'python_source_required'
        checks['data_schema2_request_binds_original_python_zip_and_partition'] = (
            request['schema_version'] == 2 and source_required and request['recipe_digest'] == recipe.digest
            and request['recipe']['python_source'] == {'path': str(source.path),
                'sha256': hashlib.sha256(source.path.read_bytes()).hexdigest(),
                'size_bytes': source.path.stat().st_size}
            and request['recipe']['python_paths'] == list(recipe.python_paths)
            and 'runtime/LICENSE.txt' in baseline and not baseline & declared_data
            and declared_data == set(projected)
            and baseline | declared_data == {name for name in request['tree']['files']
                                              if name.startswith('runtime/')})
        name, (_, original) = next(iter(projected.items()))
        target = materialized.root / name
        changed = b'X' + original[1:]
        target.write_bytes(changed)
        tamper_rejected = False
        try:
            admit_environment(recipe, materialized.root, inputs=inputs)
        except EnvironmentError as error:
            tamper_rejected = error.code == 'ENVIRONMENT_FILE_CHANGED'
        finally:
            changed_preserved = target.read_bytes() == changed
            target.write_bytes(original)
        unknown = materialized.root / 'runtime/share/unknown.txt'
        unknown.write_bytes(b'Unknown fixture bytes must survive.')
        refused = not owner.retry_cleanup()
        unknown_preserved = unknown.read_bytes() == b'Unknown fixture bytes must survive.'
        unknown.unlink()
        checks['data_unknown_and_tampered_runtime_bytes_preserved'] = (
            tamper_rejected and changed_preserved and refused and unknown_preserved)
    finally:
        _cleanup_data_fixture(owner)
    checks['data_unknown_and_tampered_runtime_bytes_preserved'] = (
        checks['data_unknown_and_tampered_runtime_bytes_preserved']
        and not owner.cleanup_pending and not materialized.root.exists())
    return checks


def _seven_fixture():
    manifest, _ = _fixture()
    tool = b'Synthetic pinned extractor; never executed.'
    members = {'release/sd-cli.exe': b'Synthetic independently decoded runtime.'}
    archive = b'AMIKA-SEVEN-FIXTURE\n' + json.dumps(
        {name: value.hex() for name, value in members.items()}, sort_keys=True).encode()
    payloads = {'extractor.exe': tool, 'runtime.7z': archive,
                'diffusion.safetensors': b'fixture-seven-diffusion',
                'vae.safetensors': b'fixture-seven-vae',
                'text-encoder.safetensors': b'fixture-seven-encoder'}
    components = []
    for component, name in zip(manifest.components, tuple(payloads)[1:]):
        payload = payloads[name]
        components.append(replace(component, url='https://engine-fixture.invalid/' + name,
                                  sha256=hashlib.sha256(payload).hexdigest(), size_bytes=len(payload),
                                  kind='7z' if component.role == 'runtime' else component.kind))
    extractor = replace(components[0], id='fixture-extractor', name='Fixture extractor',
                        url='https://engine-fixture.invalid/extractor.exe',
                        sha256=hashlib.sha256(tool).hexdigest(), size_bytes=len(tool),
                        kind='extractor', destination='engines/7zip',
                        role='runtime_library', variant='')
    return make_manifest((extractor, *components)), payloads, members


def _run_seven_proof(data_root, threads, clients, streams):
    """Derive fixture archive bytes independently of editable installed receipts."""
    if (not Path(data_root).is_absolute() or Path(data_root).exists()
            or not Path(data_root).is_relative_to(Path.cwd().resolve() / '.local')):
        raise ValueError('Synthetic proof data requires a fresh repository-local directory.')
    threads.append(get_ident())
    manifest, payloads, members = _seven_fixture()
    hardware = EngineHardware(gpu_vendor='any', free_bytes=1 << 40)
    plan = build_engine_plan(manifest, 'sdcpp', hardware, variant='vulkan')
    checks = {name: False for name in _CHECKS if name.startswith('seven_')}
    calls, retained = [], []

    class Stream(httpx.SyncByteStream):
        def __init__(self, payload):
            self.payload, self.closed = payload, False
            streams.append(self)

        def __iter__(self):
            yield self.payload

        def close(self):
            self.closed = True

    class ProcessOwner:
        def __init__(self):
            self.resources, self.released = [], False
            self.cleanup_pending = True

        def retain_resource(self, resource):
            self.resources.append(resource)

        def retry_cleanup(self):
            if not self.released:
                return False
            for resource in self.resources:
                resource.close()
            self.resources.clear()
            self.cleanup_pending = False
            return True

        def stop(self, timeout=.5):
            return self.retry_cleanup()

    class Runner:
        mode = 'normal'

        def __call__(self, command, **kwargs):
            threads.append(get_ident())
            if (not command.cwd.is_relative_to(data_root)
                    or command.executable != tool_path
                    or command.environment['TEMP'] != str(command.cwd)
                    or command.environment['TMP'] != str(command.cwd)
                    or command.arguments[0] not in ('l', 'x')):
                raise RuntimeError('Unexpected fixture proof process boundary.')
            source = Path(command.arguments[-1])
            raw = source.read_bytes()
            if not raw.startswith(b'AMIKA-SEVEN-FIXTURE\n'):
                raise RuntimeError('Unexpected synthetic archive source.')
            # Content derives solely from the pinned archive bytes, never the
            # installed tree, stage receipt or final editable receipt.
            decoded = {name: bytes.fromhex(value) for name, value in
                       json.loads(raw.split(b'\n', 1)[1]).items()}
            calls.append((command.arguments[0], command.cwd))
            if command.arguments[0] == 'l':
                listing = 'Path = fixture.7z\n----------\n' + '\n\n'.join(
                    f'Path = {name}\nSize = {len(value)}\nFolder = -\nAttributes = A\nEncrypted = -'
                    for name, value in sorted(decoded.items())) + '\n'
                if self.mode == 'cancel':
                    kwargs['cancel'].set()
                return CommandResult(0, listing.encode(), b'')
            if self.mode == 'retained':
                owner = ProcessOwner()
                for resource in kwargs.get('retained_resources', ()):
                    owner.retain_resource(resource)
                retained.append(owner)
                raise EngineProcessError('cleanup_pending', owner=owner)
            try:
                for name, value in decoded.items():
                    target = command.cwd / name
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(value)
            finally:
                for resource in kwargs.get('retained_resources', ()):
                    resource.close()
            return CommandResult(0, b'', b'')

    runner = Runner()
    store = EngineInstallStore(data_root, archive_runner=runner, proof_disk_probe=lambda _: 1 << 40)
    tool_path = store.path('downloads/' + manifest.components[0].sha256 + '.blob')

    def transport(request):
        threads.append(get_ident())
        name = request.url.path.removeprefix('/')
        if (request.url.host != 'engine-fixture.invalid' or name not in payloads
                or request.headers.get('authorization') or request.headers.get('range')):
            raise RuntimeError('Unexpected synthetic proof download.')
        payload = payloads[name]
        return httpx.Response(200, headers={'content-length': str(len(payload))}, stream=Stream(payload))

    with httpx.Client(transport=httpx.MockTransport(transport), trust_env=False) as client:
        clients.append(client)
        installer = EngineInstaller(store, EngineDownloader(store, transport=client),
            EngineArchiveExtractor(runner=runner, disk_probe=lambda _: 1 << 40),
            disk_probe=lambda _: 1 << 40)
        installed = installer.install(plan, LicenseAcceptance(plan.digest,
            tuple(item.key for item in plan.licenses), True), download_consent=True)
    proof_calls = [cwd for _, cwd in calls if 'proofs' in cwd.parts]
    with store.admit(plan) as admitted:
        checks['seven_independent_source_proof_admitted'] = (
            installed.plan_digest == admitted.plan_digest == plan.digest
            and len(admitted.files) == 5 and bool(proof_calls)
            and all(cwd.is_relative_to(store.root / 'proofs') for cwd in proof_calls))
    receipt_path = store.plan_path(plan) / 'receipt.json'
    original_receipt = read_json(receipt_path)
    target = installed.root / 'engines/sdcpp/sd-cli.exe'
    original = members['release/sd-cli.exe']
    changed = b'X' * len(original)
    target.write_bytes(changed)
    forged = deepcopy(original_receipt)
    forged['tree']['files']['engines/sdcpp/sd-cli.exe'] = file_record(target)
    store.write_json(receipt_path, forged, replace=True, expected=original_receipt)
    try:
        store.inspect(plan)
    except EngineInstallError as error:
        checks['seven_rewritten_receipt_rejected_by_source'] = (
            error.code == 'archive_provenance_changed' and target.read_bytes() == changed
            and read_json(receipt_path) == forged)
    target.write_bytes(original)
    store.write_json(receipt_path, original_receipt, replace=True, expected=forged)
    saved_tool = tool_path.read_bytes()
    tool_path.write_bytes(b'Y' * len(saved_tool))
    before = len(calls)
    try:
        store.inspect(plan)
    except EngineInstallError:
        checks['seven_extractor_source_pin_required'] = len(calls) == before
    tool_path.write_bytes(saved_tool)
    runner.mode = 'cancel'
    cancellation = Event()
    admitted = False
    try:
        with store.admit(plan, cancel=cancellation):
            admitted = True
    except EngineInstallError:
        checks['seven_cancelled_proof_never_admitted'] = cancellation.is_set() and not admitted
    runner.mode = 'retained'
    held_error, admitted = None, False
    try:
        with store.admit(plan):
            admitted = True
    except EngineInstallError as error:
        held_error = error
    owners = tuple(getattr(held_error, 'retained_owners', ()))
    processes = tuple(process for owner in owners
                      for process in getattr(owner, 'process_owners', ()))
    checks['seven_process_owner_retained_before_admission'] = (
        not admitted and held_error is not None and len(retained) == 1
        and retained[0] in (*owners, *processes) and retained[0].cleanup_pending
        and bool(retained[0].resources) and retained[0].retry_cleanup() is False)
    proof_owners = [owner for owner in owners if hasattr(owner, 'stage')]
    proof_root = next((owner.stage for owner in proof_owners), None)
    unknown = None
    try:
        if proof_root is not None:
            if not Path(proof_root).is_relative_to(store.root / 'proofs'):
                raise RuntimeError('Synthetic proof ownership escaped its isolated root.')
            unknown = Path(proof_root) / 'fixture-unknown.txt'
            unknown.write_bytes(b'Explicit fixture unknown bytes.')
        retained[0].released = True
        retained[0].retry_cleanup()
        refused = [owner for owner in proof_owners if owner.retry_cleanup() is False]
        checks['seven_proof_cleanup_preserves_unknown_bytes'] = (
            unknown is not None and bool(refused) and unknown.read_bytes() == b'Explicit fixture unknown bytes.'
            and Path(proof_root).is_relative_to(store.root / 'proofs'))
    finally:
        if unknown is not None and unknown.exists():
            unknown.unlink()
        for owner in proof_owners:
            if not owner.retry_cleanup():
                raise RuntimeError('Synthetic proof cleanup did not finish.')
        runner.mode = 'normal'
    return checks


def _run_restart_review(data, *, manifest, hardware, worker, wait, windows, runtimes, threads):
    """Exercise native recovery with explicit synthetic lock/pointer metadata."""
    checks = {name: False for name in _CHECKS if name.startswith('restart_')}
    original = build_engine_plan(manifest, 'sdcpp', hardware, variant='vulkan')
    fresh_hardware = replace(hardware, free_bytes=1)
    replays, events, unknown = [], [], []

    class Installer:
        def __init__(self, root):
            self.store = EngineInstallStore(root)

        def install(self, *args, **kwargs):
            replays.append('install')
            raise RuntimeError('Restart review replayed installation.')

        def inspect(self, *args, **kwargs):
            replays.append('inspect')
            raise RuntimeError('Restart review replayed inspection.')

        def recover(self, *args, **kwargs):
            replays.append('recover')
            raise RuntimeError('Restart review replayed installation recovery.')

    def hardware_probe(root, *, cancel):
        threads.append(get_ident())
        return fresh_hardware

    def runtime_factory(**kwargs):
        owner = EngineSettingsRuntime(**kwargs, manifest_loader=lambda: manifest,
            hardware_probe=hardware_probe, installer_factory=Installer, timeout=10, poll_interval=5)
        owner.event.connect(lambda value: events.append(value)
                            if value.get('status') != 'progress' else None)
        runtimes.append(owner)
        return owner

    def action(form, method):
        count = len(events)
        if getattr(form, method)() is not True:
            raise RuntimeError('Native restart action rejected.')
        wait(lambda: len(events) > count and not form.runtime.work_pending)
        return events[-1]

    restored = []
    for pointer in ('pending', 'selected'):
        root = data / pointer
        store = worker(lambda: EngineInstallStore(root))
        unknown_path = store.path('proofs/inert/unknown.bin')
        payload = b'Unknown inert proof bytes; explicit recovery must preserve them.'

        def prepare_metadata():
            store.write_json(store.path(f'{pointer}-sdcpp.json'),
                             {'schema_version': 1, 'plan': plan_to_wire(original)})
            if pointer == 'selected':
                # Selection review requires a receipt-presence marker. This
                # metadata fixture never inspects or admits installation bytes.
                store.write_json(store.plan_path(original) / 'receipt.json',
                                 {'fixture_metadata_only': True})
            unknown_path.parent.mkdir(parents=True)
            unknown_path.write_bytes(payload)
            for name, token in (('install.lock', 'a'), ('proof.lock', 'b')):
                store.path(name).write_bytes(json.dumps(
                    {'format': 1, 'pid': 2**32 - 1, 'token': token * 32}).encode('ascii'))

        worker(prepare_metadata)
        unknown.append((unknown_path, payload))
        window = EngineSettingsWindow(AppPaths(root), runtime_factory=runtime_factory)
        windows.append(window)
        window.show()
        form = window.form
        form.engine.setCurrentIndex(form.engine.findData('sdcpp'))
        failed = action(form, 'request_plan')
        available = (failed['status'] == 'failed' and form.plan is None
                     and form.runtime.reviewed_digest is None and form.recover_button.isEnabled())
        event = action(form, 'request_recovery')
        good = (event['status'] == 'ok' and event['operation'] == 'recover_review'
                and form.plan['digest'] == original.digest
                and form.runtime.reviewed_digest == original.digest
                and form.plan['variant'] == 'vulkan' and form.plan['ready'] is False
                and 'INSUFFICIENT_DISK' in form.plan['review_blockers']
                and not form.download_consent.isChecked()
                and all(not box.isChecked() for _, box in form._licenses)
                and not form.install_button.isEnabled())
        checks[f'restart_{pointer}_digest_preserved'] = good
        restored.append(available)
        if not good:
            raise RuntimeError('Restart review did not preserve its original plan.')
    checks['restart_review_available_after_dead_lock'] = all(restored)
    checks['restart_recovery_preserves_unknown_bytes'] = all(
        worker(path.read_bytes) == payload for path, payload in unknown)

    preserved = []
    for name, payload in (
        ('live', json.dumps({'format': 1, 'pid': os.getpid(), 'token': 'c' * 32}).encode('ascii')),
        ('unknown', b'Unknown lock metadata'),
    ):
        root = data / name
        store = worker(lambda: EngineInstallStore(root))
        path = store.path('proof.lock')

        def prepare_lock():
            path.parent.mkdir(parents=True)
            path.write_bytes(payload)

        worker(prepare_lock)
        window = EngineSettingsWindow(AppPaths(root), runtime_factory=runtime_factory)
        windows.append(window)
        window.show()
        form = window.form
        form.engine.setCurrentIndex(form.engine.findData('sdcpp'))
        event = action(form, 'request_recovery')
        preserved.append(event['status'] == 'failed' and form.plan is None
                         and form.runtime.reviewed_digest is None
                         and worker(path.read_bytes) == payload)
    checks['restart_live_unknown_locks_preserved'] = all(preserved)
    checks['restart_recovery_does_not_replay_installation'] = not replays
    return checks


def run_engine_probe(data_dir, report_path):
    """Exercise only explicit synthetic downloads and native worker-owned controls."""
    data, report = _selection(Path(data_dir), Path(report_path))
    app = QApplication.instance() or QApplication(['amika-engine-probe'])
    gui = get_ident()
    checks = dict.fromkeys(_CHECKS, False)
    result = {'valid': False, 'checks': checks, 'download_fixture': True,
              'hardware_fixture': True, 'archive_fixture': True,
              'seven_provenance_fixture': True, 'real_extractor_executed': False,
              'restart_gui_recovery_fixture': True, 'restart_selected_metadata_only': True,
              'real_process_death_verified': False,
              'semantic_catalog_metadata_only': True,
              'data_wheel_and_runtime_projection_fixture': True,
              'optional_environment_bootstrap_verified': False,
              'real_endpoint_contacted': False, 'optional_model_installed': False,
              'engine_startup_verified': False, 'physical_device_verified': False,
              'full_feature_parity': False, 'migration_accepted': False,
              'release_accepted': False}
    manifest, payloads = _fixture()
    hardware = EngineHardware(gpu_vendor='any', free_bytes=1 << 40)
    selected_plan = build_engine_plan(manifest, 'sdcpp', hardware, variant='vulkan')
    threads, hardware_calls, requests, clients, streams = [], [], [], [], []
    windows, runtimes, terminal_events = [], [], []
    held_entered, held_release = Event(), Event()
    stage = 'opening'
    fixture_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix='engine-probe-fixture')

    def wait(predicate, timeout=12):
        deadline = time.monotonic() + timeout
        while not predicate() and time.monotonic() < deadline:
            app.processEvents()
            time.sleep(.002)
        if not predicate():
            raise RuntimeError('Engine fixture did not complete.')

    def worker(function):
        def run():
            threads.append(get_ident())
            return function()
        task = fixture_executor.submit(run)
        wait(task.done)
        return task.result()

    class Stream(httpx.SyncByteStream):
        def __init__(self, content, fail):
            self.content, self.fail, self.closed = content, fail, False
            streams.append(self)

        def __iter__(self):
            threads.append(get_ident())
            if self.fail == 'before_chunk':
                raise httpx.ReadError('Synthetic interrupted stream.')
            yield self.content[:CHUNK_BYTES]
            if self.fail == 'after_chunk':
                raise httpx.ReadError('Synthetic interrupted stream.')
            if len(self.content) > CHUNK_BYTES:
                yield self.content[CHUNK_BYTES:]

        def close(self):
            self.closed = True

    def transport(request):
        threads.append(get_ident())
        if (request.url.host != 'engine-fixture.invalid'
                or request.method != 'GET' or request.headers.get('authorization')):
            raise RuntimeError('Unexpected fixture endpoint.')
        name = request.url.path.removeprefix('/')
        if name not in payloads:
            raise RuntimeError('Unexpected fixture component.')
        offset = 0
        requested = request.headers.get('range')
        if requested:
            first, _, last = requested.removeprefix('bytes=').partition('-')
            if not requested.startswith('bytes=') or last != str(len(payloads[name]) - 1):
                raise RuntimeError('Unexpected fixture range.')
            offset = int(first)
        requests.append({'name': name, 'offset': offset,
                         'etag': request.headers.get('if-range')})
        payload = payloads[name]
        headers = {'etag': '"engine-fixture-v1"', 'content-length': str(len(payload) - offset)}
        if offset:
            headers['content-range'] = f'bytes {offset}-{len(payload)-1}/{len(payload)}'
        fail = None
        if name == 'diffusion.safetensors' and stage == 'interruption':
            fail = 'after_chunk' if not offset else 'before_chunk'
        return httpx.Response(206 if offset else 200, headers=headers,
                              stream=Stream(payload[offset:], fail))

    class Installer:
        def __init__(self, root):
            self.store = EngineInstallStore(root)

        def install(self, *args, **kwargs):
            threads.append(get_ident())
            with httpx.Client(transport=httpx.MockTransport(transport), trust_env=False) as client:
                clients.append(client)
                downloader = EngineDownloader(self.store, transport=client)
                return EngineInstaller(self.store, downloader,
                                       disk_probe=lambda _: hardware.free_bytes).install(*args, **kwargs)

        def inspect(self, plan):
            threads.append(get_ident())
            return EngineInstaller(self.store).inspect(plan)

        def recover(self, plan, **kwargs):
            threads.append(get_ident())
            return EngineInstaller(self.store).recover(plan, **kwargs)

    def hardware_probe(root, *, cancel):
        threads.append(get_ident())
        hardware_calls.append(True)
        return hardware

    def runtime_factory(**kwargs):
        owner = EngineSettingsRuntime(**kwargs, manifest_loader=lambda: manifest,
                                      hardware_probe=hardware_probe, installer_factory=Installer,
                                      timeout=10, poll_interval=5)
        owner.event.connect(lambda value: terminal_events.append(value)
                            if value.get('status') != 'progress' else None)
        runtimes.append(owner)
        return owner

    def action(form, method):
        count = len(terminal_events)
        if getattr(form, method)() is not True:
            raise RuntimeError('Native fixture action was rejected.')
        wait(lambda: len(terminal_events) > count and not form.runtime.work_pending)
        return terminal_events[-1]

    def direct_install(owner, keys, consent):
        count = len(terminal_events)
        try:
            owner.submit('install', plan_digest=selected_plan.digest,
                         accepted_license_keys=keys, download_consent=consent)
        except EngineSettingsRuntimeError as error:
            return {'code': error.code}
        wait(lambda: len(terminal_events) > count and not owner.work_pending)
        return terminal_events[-1]

    try:
        window = EngineSettingsWindow(AppPaths(data), runtime_factory=runtime_factory)
        windows.append(window)
        window.show()
        form = window.form
        checks['opening_has_no_download_or_hardware_work'] = not requests and not hardware_calls
        form.engine.setCurrentIndex(form.engine.findData('sdcpp'))
        form.variant.setCurrentIndex(form.variant.findData('vulkan'))
        stage = 'plan'
        event = action(form, 'request_plan')
        checks['native_plan_binds_exact_files_and_licenses'] = (
            event['status'] == 'ok' and form.plan['digest'] == selected_plan.digest
            and len(form.plan['components']) == 4 and len(form._licenses) == 1
            and form.plan['ready'] is True)
        if not checks['native_plan_binds_exact_files_and_licenses']:
            raise RuntimeError('Synthetic plan was not admitted.')
        stage = 'consent'
        before = len(requests)
        checks['download_consent_is_required'] = (
            form.request_install() is False and not form.install_button.isEnabled()
            and direct_install(window.runtime, tuple(item.key for item in selected_plan.licenses),
                               False)['code'] == 'DOWNLOAD_CONSENT_REQUIRED'
            and len(requests) == before)
        form.download_consent.setChecked(True)
        checks['every_license_is_required'] = (
            form.request_install() is False
            and direct_install(window.runtime, (), True)['code'] == 'LICENSE_ACCEPTANCE_REQUIRED'
            and len(requests) == before)
        if not checks['download_consent_is_required'] or not checks['every_license_is_required']:
            raise RuntimeError('Synthetic consent was not enforced.')
        for _, checkbox in form._licenses:
            checkbox.setChecked(True)
        stage = 'interruption'
        event = action(form, 'request_install')
        store = EngineInstallStore(data)
        checks['interrupted_download_has_no_installation_success'] = (
            event['status'] == 'failed' and worker(lambda: store.inspect(selected_plan)) is None
            and any(item['name'] == 'diffusion.safetensors' and not item['offset'] for item in requests))
        if not checks['interrupted_download_has_no_installation_success']:
            raise RuntimeError('Synthetic interruption did not reach its boundary.')
        stage = 'recovery'
        before = len(requests)
        recovered = action(form, 'request_recovery')
        checks['explicit_recovery_has_no_download_replay'] = (
            recovered['status'] == 'ok' and recovered['value']['installed'] is False
            and len(requests) == before)
        if not checks['explicit_recovery_has_no_download_replay']:
            raise RuntimeError('Synthetic recovery was not admitted.')
        stage = 'resume'
        before_resume = len(requests)
        event = action(form, 'request_install')
        installed = worker(lambda: store.inspect(selected_plan))
        checks['verified_resume_preserves_partial_identity'] = any(
            item['name'] == 'diffusion.safetensors' and item['offset'] == CHUNK_BYTES
            and item['etag'] == '"engine-fixture-v1"' for item in requests[before_resume:])
        checks['native_install_has_exact_receipt'] = (
            event['status'] == 'ok' and event['value']['installed'] is True and installed is not None
            and len(installed.files) == 4 and installed.plan_digest == selected_plan.digest)
        if not checks['native_install_has_exact_receipt']:
            raise RuntimeError('Synthetic receipt was not admitted.')
        stage = 'tamper'
        target = installed.root / 'models/vae.safetensors'
        original = payloads['vae.safetensors']
        changed = b'X' * len(original)
        worker(lambda: target.write_bytes(changed))
        event = action(form, 'request_inspect')
        checks['same_size_tamper_rejected_without_deletion'] = (
            event['status'] == 'failed' and worker(target.read_bytes) == changed)
        worker(lambda: target.write_bytes(original))
        event = action(form, 'request_inspect')
        checks['explicit_inspection_after_restore'] = (
            event['status'] == 'ok' and event['value']['installed'] is True)
        stage = 'bge'
        form.engine.setCurrentIndex(form.engine.findData('bge'))
        event = action(form, 'request_plan')
        checks['bge_requires_separate_managed_catalog'] = (
            event['status'] == 'ok' and form.plan['ready'] is False
            and 'MANAGED_CPYTHON_CATALOG_REQUIRED' in form.plan['blockers']
            and 'MEMORY_PACKAGE_CATALOG_REQUIRED' in form.plan['blockers']
            and 'MEMORY_MODEL_CATALOG_REQUIRED' in form.plan['blockers']
            and not form.install_button.isEnabled())
        stage = 'seven_provenance'
        checks.update(worker(lambda: _run_seven_proof(data / 'seven-proof', threads, clients, streams)))
        stage = 'restart_recovery'
        checks.update(_run_restart_review(data / 'restart', manifest=manifest, hardware=hardware,
            worker=worker, wait=wait, windows=windows, runtimes=runtimes, threads=threads))
        stage = 'semantic_catalog'
        checks.update(worker(lambda: _run_semantic_catalog(data / 'semantic-catalog', threads)))
        stage = 'data_projection'
        checks.update(worker(lambda: _run_data_projection(data / 'data-projection', threads)))
        stage = 'cancellation'

        def held_hardware(root, *, cancel):
            threads.append(get_ident())
            held_entered.set()
            if not held_release.wait(10):
                raise RuntimeError('Held fixture exceeded bound.')
            return hardware

        held = EngineSettingsRuntime(root=data / 'held', manifest_loader=lambda: manifest,
                                     hardware_probe=held_hardware, installer_factory=Installer,
                                     timeout=10, poll_interval=5)
        held_events = []
        held.event.connect(lambda value: held_events.append(value))
        runtimes.append(held)
        held.submit('plan', engine='sdcpp', variant='vulkan')
        wait(held_entered.is_set)
        held.cancel()
        checks['cancelled_plan_retains_actual_worker'] = (
            held.work_pending and held.busy and held.reviewed_digest is None)
        held_release.set()
        wait(lambda: not held.work_pending)
        checks['late_cancelled_plan_cannot_enable_install'] = (
            held.reviewed_digest is None and held_events
            and all(event['status'] != 'ok' for event in held_events))
        checks['installation_and_hardware_io_off_gui'] = bool(threads) and all(
            thread != gui for thread in threads)
    except Exception:
        result['failed_stage'] = stage
    finally:
        held_release.set()
        clean = True
        for owner in windows:
            clean = owner.shutdown(timeout=3) and clean
        for owner in runtimes:
            clean = owner.shutdown(timeout=3) and clean
        fixture_executor.shutdown(wait=True, cancel_futures=False)
        checks['all_http_owners_closed'] = all(client.is_closed for client in clients) and all(
            stream.closed for stream in streams)
        checks['all_workers_stopped'] = clean and all(not owner.busy for owner in runtimes)
        checks['native_roots_disposed'] = dispose_probe_roots(
            [*windows, *runtimes], cleanup_confirmed=checks['all_workers_stopped'], application=app)
        public = json.dumps(result)
        checks['report_has_no_private_values'] = all(value not in public for value in (
            'engine-fixture.invalid', 'engine-license.invalid', str(data),
            'Synthetic interrupted stream.', 'Synthetic fixture executable'))
        result['valid'] = all(checks.values())
        with _pin_cache(report.parent, create=True):
            with report.open('x', encoding='utf-8') as output:
                json.dump(result, output, indent=2)
    return result
