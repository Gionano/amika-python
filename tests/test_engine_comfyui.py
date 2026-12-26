"""Reviewed ComfyUI Setup, reopen, ownership and PAP transport fixtures."""

import asyncio
from dataclasses import replace
from hashlib import sha256
import io
import json
from types import SimpleNamespace
from zipfile import ZipFile

import httpx
import pytest

from amika.pap.contracts import PapError
from amika.pap.providers.managed import ComfyUiManagedProvider
from amika.setup import engine_comfyui
from amika.setup.engine_contract import ContractFile, ContractLicense, WheelDistribution
from amika.setup.engine_download import EngineDownloader
from amika.setup.engine_hardware import EngineHardware
from amika.setup.engine_install import EngineInstaller, review_local_models
from amika.setup.engine_manifest import make_manifest
from amika.setup.engine_plan import LicenseAcceptance, build_engine_plan
from amika.setup.engine_store import EngineInstallError, EngineInstallStore
from test_engine_contract import fixture_contract
from test_engine_install import RoutingTransport, SevenRunner
from test_engine_wheels import wheel_fixture


def _contract_file(path, component, data):
    return ContractFile(path, sha256(data).hexdigest(), len(data), component)


def _fixture(root):
    contract, components = fixture_contract('comfyui')
    sources = {item.id: item for item in components}
    payloads = {}

    def source(key, data, **fields):
        item = fields.pop('template', sources.get(key, sources['python']))
        sources[key] = replace(item, id=key, sha256=sha256(data).hexdigest(), size_bytes=len(data), **fields)
        payloads[sources[key].url] = data

    exe = _contract_file('runtime/comfyui/python_embeded/python.exe', 'python', b'inert')
    pth = _contract_file('runtime/comfyui/python_embeded/python313._pth', 'python', b'.')
    dll = _contract_file('runtime/comfyui/python_embeded/python313.dll', 'python', b'inert dll')
    main = _contract_file('runtime/comfyui/ComfyUI/main.py', 'python', b'never executed')
    dist = contract.service.bundled_distributions[0]
    runtime = {exe.path: b'inert', pth.path: b'.', dll.path: b'inert dll', main.path: b'never executed',
               dist.metadata_file.path: dist.metadata_file.path.encode(),
               dist.record_file.path: dist.record_file.path.encode()}
    seven = json.dumps({'directories': [], 'files': {
        'release/' + name.removeprefix('runtime/comfyui/'): value.decode()
        for name, value in runtime.items()}}).encode()
    source('python', seven, url='https://fixture.invalid/portable.7z')
    source('extractor', b'fixture extractor', url='https://fixture.invalid/7zr.exe',
           kind='extractor', destination='tools/7zip', role='runtime_library')
    for role, folder in (('diffusion', 'diffusion_models'), ('vae', 'vae'), ('text_encoder', 'text_encoders')):
        source(role, role.encode(), url=f'https://fixture.invalid/{role}.bin', kind='file',
               destination=f'models/{folder}/{role}.bin', role=role)

    node_destination = 'runtime/comfyui/ComfyUI/custom_nodes/ComfyUI-GGUF'
    node_contents = {'__init__.py': b'fixture node', 'requirements.txt': b'gguf\nprotobuf\n'}
    with io.BytesIO() as stream:
        with ZipFile(stream, 'w') as archive:
            for name, data in node_contents.items():
                archive.writestr(f'node/{name}', data)
        source('node', stream.getvalue(), destination=node_destination)
    source('license', b'licenses/fixture.txt')

    wheels = []
    terms = list(contract.licenses)
    for name in ('gguf', 'pip', 'protobuf'):
        key = f'wheel-{name}'
        terms_path = f'{name}-1.0.0.dist-info/licenses/LICENSE'
        path, spec = wheel_fixture(root, name=name, version='1.0.0', python='>=3.13',
                                   additions=((terms_path, b'fixture terms'),))
        destination = f'wheels/{spec.filename}'
        url = f'https://fixture.invalid/{spec.filename}'
        source(key, path.read_bytes(), url=url, destination=destination, role='package', kind='wheel',
               template=sources['wheel-gguf'])
        path.unlink()
        terms.append(ContractLicense(name, 'Wheel fixture terms', url,
                                    _contract_file(f'{destination}/{terms_path}', key, b'fixture terms')))
        wheels.append(WheelDistribution(name, spec.version, key, spec.filename, spec.metadata_sha256,
            spec.wheel_metadata_sha256, spec.record_sha256, '>=3.13', (), (),
            ('py3-none-any',), (), (), (name,)))
    environment = dict(contract.python.marker_environment)
    environment.update(implementation_version='3.13.14', python_full_version='3.13.14', python_version='3.13')
    python = replace(contract.python, version='3.13.14', abi_tag='cp313', executable=exe,
                     stdlib_files=(pth,), native_files=(dll,), environment_strategy='offline_embedded',
                     marker_environment=tuple(sorted(environment.items())))
    service = replace(contract.service, script=main, main_file=main,
        node_files=tuple(_contract_file(f'{node_destination}/{name}', 'node', data)
                         for name, data in node_contents.items()),
        node_requirements=('gguf', 'protobuf'), bundled_distributions=(replace(dist, requires_python='>=3.13'),))
    contract = replace(contract, python=python, service=service, source_component_ids=tuple(sorted(sources)),
                      wheels=tuple(wheels), roots=('gguf==1.0.0', 'pip==1.0.0', 'protobuf==1.0.0', 'torch==1.0.0'),
                      licenses=tuple(terms))
    manifest = make_manifest(tuple(sources.values()), schema_version=4, contracts=(contract,))
    plan = build_engine_plan(manifest, 'comfyui', EngineHardware(gpu_vendor='nvidia', free_bytes=10**12))
    transport = RoutingTransport(payloads)
    return plan, manifest, transport


@pytest.mark.parametrize('reuse_models', [False, True])
def test_setup_selects_after_owned_probe_and_reopens_from_receipt(tmp_path, monkeypatch, reuse_models):
    plan, manifest, transport = _fixture(tmp_path)
    assert plan.ready, plan.blockers
    local = {}
    free = plan.required_bytes
    if reuse_models:
        paths = []
        for role in ('diffusion', 'text_encoder', 'vae'):
            path = tmp_path / f'previously-downloaded-{role}.bin'
            path.write_bytes(role.encode())
            paths.append(path)
        local = review_local_models(plan, paths)
        total = sum(path.stat().st_size for path in paths)
        free -= 2 * total
        reused = build_engine_plan(manifest, 'comfyui', replace(plan.hardware, free_bytes=free),
                                   local_model_ids=tuple(sorted(local)))
        assert reused.required_bytes == free and reused.download_bytes == plan.download_bytes - total
        plan = reused
    store = EngineInstallStore(tmp_path, archive_runner=SevenRunner(), proof_disk_probe=lambda _: 10**12)
    install = EngineInstaller(store, EngineDownloader(store, transport), disk_probe=lambda _: free)
    acceptance = LicenseAcceptance(plan.digest, tuple(item.key for item in plan.licenses))
    launches = []

    class Job:
        running = True
        cleanup_pending = True

        def __init__(self, resources):
            self.resources = resources

        def stop(self, timeout_seconds=5):
            for resource in self.resources:
                assert resource.close()
            self.running = self.cleanup_pending = False
            return True

    def launch(command, *, retained_resources, **kwargs):
        launches.append(command)
        assert command.executable.name == 'python.exe'
        for package in ('gguf', 'pip', 'protobuf'):
            assert any(arg.endswith(package) for arg in command.arguments)
        return Job(retained_resources)

    monkeypatch.setattr(engine_comfyui, 'start_owned_process', launch)
    monkeypatch.setattr(engine_comfyui, '_wait_ready', lambda *args: (_ for _ in ()).throw(
        EngineInstallError('unready_fixture')))
    if reuse_models:
        source = local['diffusion']
        original = source.read_bytes()
        source.write_bytes(b'x' * len(original))
        with pytest.raises(EngineInstallError, match='local_model_mismatch'):
            install.install(plan, acceptance, download_consent=True, local_models=local)
        assert not transport.requests
        source.write_bytes(original)
        with monkeypatch.context() as interrupted:
            def stop_before_download(*args, **kwargs):
                raise EngineInstallError('interrupted_before_download')

            interrupted.setattr(install, '_stage_component', stop_before_download)
            with pytest.raises(EngineInstallError, match='interrupted_before_download'):
                install.install(plan, acceptance, download_consent=True, local_models=local)
        assert install.local_model_credit(plan) == total
        for path in local.values():
            path.unlink()
        free -= total
    with pytest.raises(EngineInstallError, match='unready_fixture'):
        install.install(plan, acceptance, download_consent=True)
    assert store.selected_plan('comfyui', manifest=manifest) is None
    assert install.inspect(plan) is None
    monkeypatch.setattr(engine_comfyui, '_wait_ready', lambda *args: None)
    recovered = install.recover(plan)
    assert recovered.plan_digest == plan.digest
    assert len(transport.requests) == len(plan.components) - len(local)
    for component in plan.components:
        if component.id in local:
            assert not store.path(f'downloads/{component.sha256}.blob').exists()
            assert (recovered.root / component.destination).read_bytes() == component.role.encode()
    restarted_store = EngineInstallStore(tmp_path, archive_runner=SevenRunner(), proof_disk_probe=lambda _: 10**12)
    restarted = EngineInstaller(restarted_store)
    selected = restarted_store.selected_plan('comfyui', manifest=manifest)
    service = restarted.start_comfyui_installation(selected, manifest=manifest)
    assert service.running and service.close() and not service.running
    assert '--cpu' in launches[0].arguments and '--cpu' not in launches[-1].arguments
    assert not restarted_store.path('pending-comfyui.json').exists()
    if reuse_models:
        target = recovered.root / next(c.destination for c in plan.components if c.id == 'diffusion')
        target.write_bytes(b'x' * target.stat().st_size)
        with pytest.raises(EngineInstallError, match='installation_changed'):
            restarted.start_comfyui_installation(selected, manifest=manifest)


def test_managed_pap_provider_adopts_owned_url_and_releases_after_restart(tmp_path, monkeypatch):
    import amika.pap.providers.managed as managed
    from amika.pap.providers.comfyui import ComfyUiProvider

    services, urls = [], []

    def launch(self):
        service = SimpleNamespace(port=8180 + len(services), running=True)
        service.base_url = f'http://127.0.0.1:{service.port}'
        def close():
            service.running = False
            return True
        service.close = close
        services.append(service)
        return service

    def transport(service, port):
        assert port == service.port
        def request(req):
            urls.append(str(req.url))
            return httpx.Response(200, json={'system': {}, 'devices': []})
        return httpx.MockTransport(request)

    real_prepare = ComfyUiProvider.prepare
    monkeypatch.setattr(managed, 'OwnedLoopbackTransport', transport)
    monkeypatch.setattr(ComfyUiManagedProvider, '_launch', launch)

    async def check():
        provider = ComfyUiManagedProvider({'comfy_url': 'https://invalid.invalid'}, data_root=tmp_path)
        with pytest.raises(PapError, match='unavailable'):
            await provider.generate(None)
        provider.workflow, provider.resolved = {}, {}
        await provider.prepare()
        assert provider.reason == 'READY'
        await provider.release()
        assert provider.reason == 'ENGINE_SETUP_REQUIRED'
        assert not services[0].running
        await provider.prepare()
        await provider.release()
        assert not services[1].running and not provider.retained_owners
        assert urls == ['http://127.0.0.1:8180/system_stats', 'http://127.0.0.1:8181/system_stats']

    assert ComfyUiManagedProvider.prepare is not real_prepare
    asyncio.run(check())
