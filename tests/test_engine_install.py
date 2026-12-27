from contextlib import contextmanager
from dataclasses import replace
import hashlib
import io
import json
import os
from pathlib import Path
import threading
from types import SimpleNamespace
import zipfile

import pytest

from amika.setup.engine_download import EngineDownloader
from amika.setup.engine_hardware import EngineHardware
from amika.setup.engine_install import EngineInstaller, _publish
from amika.setup import engine_bge_launch, engine_bootstrap, engine_install, engine_plan
from amika.setup.engine_manifest import EngineComponent, make_manifest
from amika.setup.engine_plan import LicenseAcceptance, build_engine_plan, EnginePlanError
from amika.setup.engine_probe import _data_environment_fixture, _with_bundled_bge_service
from amika.setup.engine_process import CommandResult, ProcessCommand, retained_process_owners, start_owned_process
from amika.setup.engine_resources import EngineResourceError
from amika.setup.engine_runtime import _Backend
from amika.setup.engine_store import EngineInstallError, EngineInstallStore, file_record
from test_engine_catalog import bundled_catalog_fixture
from test_engine_download import Response
from test_engine_resources import worker
from test_engine_process import Backend


class RoutingTransport:
    def __init__(self, content):
        self.content = content
        self.requests = []

    @contextmanager
    def stream(self, method, url, *, headers):
        self.requests.append((url, dict(headers)))
        yield Response([self.content[url]], headers={"content-length": str(len(self.content[url]))})


def fixture(tmp_path):
    runtime = io.BytesIO()
    with zipfile.ZipFile(runtime, "w") as archive:
        archive.writestr("release/bin/sd-cli.exe", b"synthetic executable")
        archive.writestr("release/licenses/LICENSE", b"synthetic license")
    components, content = [], {}
    for role in ("runtime", "diffusion", "vae", "text_encoder"):
        payload = runtime.getvalue() if role == "runtime" else (role + " fixture").encode()
        url = f"https://fixture.invalid/{role}.{'zip' if role == 'runtime' else 'bin'}"
        destination = "runtime/sdcpp/vulkan" if role == "runtime" else f"models/{role}.bin"
        components.append(EngineComponent(role, role, url, hashlib.sha256(payload).hexdigest(),
            len(payload), "MIT", "https://fixture.invalid/license", role, destination,
            True, ("sdcpp",), role, variant="vulkan" if role == "runtime" else "", version="1.0"))
        content[url] = payload
    manifest = make_manifest(components)
    plan = build_engine_plan(manifest, "sdcpp", EngineHardware(gpu_vendor="any", free_bytes=1024**3),
                             variant="vulkan")
    store = EngineInstallStore(tmp_path)
    transport = RoutingTransport(content)
    installer = EngineInstaller(store, EngineDownloader(store, transport), disk_probe=lambda _: 1024**3)
    acceptance = LicenseAcceptance(plan.digest, tuple(license.key for license in plan.licenses))
    return plan, manifest, store, installer, acceptance, transport


class SevenRunner:
    """Independent fixture decoder; never reads installation receipts or files."""
    def __init__(self):
        self.calls = []
        self.proof_failure = None
        self.owner = None

    def __call__(self, command, **kwargs):
        from amika.setup.engine_process import EngineProcessError
        self.calls.append(command)
        document = json.loads(Path(command.arguments[-1]).read_bytes())
        if command.arguments[0] == "l":
            records = []
            for name in document["directories"]:
                records.append(f"Path = {name}\nSize = 0\nFolder = +\nAttributes = D\nEncrypted = -")
            for name, payload in document["files"].items():
                records.append(f"Path = {name}\nSize = {len(payload.encode())}\nFolder = -\nAttributes = A\nEncrypted = -")
            return SimpleNamespace(exit_code=0,
                stdout=("Path = source.7z\n----------\n" + "\n\n".join(records)).encode())
        proof = "proofs" in command.cwd.parts
        if proof and self.proof_failure == "retained":
            self.owner = PendingProcess(kwargs.get("retained_resources", ()))
            raise EngineProcessError("deadline", self.owner)
        for name in document["directories"]:
            (command.cwd / name).mkdir(parents=True, exist_ok=True)
        for name, payload in document["files"].items():
            target = command.cwd / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(payload.encode())
        for resource in kwargs.get("retained_resources", ()):
            resource.close()
        return SimpleNamespace(exit_code=0, stdout=b"")


class PendingProcess:
    def __init__(self, resources=()):
        self.resources = list(resources)
        self.cleanup_pending = True
        self.release_allowed = False

    def retain_resource(self, resource):
        self.resources.append(resource)

    def stop(self, timeout_seconds=.5):
        if not self.release_allowed:
            return False
        for resource in self.resources:
            resource.close()
        self.resources.clear()
        self.cleanup_pending = False
        return True


def seven_fixture(tmp_path):
    plan, _, _, _, _, transport = fixture(tmp_path)
    content = dict(transport.content)
    runtime = plan.components[0]
    payload = json.dumps({"directories": ["release", "release/bin", "release/empty"],
        "files": {"release/bin/sd-cli.exe": "synthetic7z executable"}}, sort_keys=True).encode()
    runtime = replace(runtime, url="https://fixture.invalid/runtime.7z",
                      sha256=hashlib.sha256(payload).hexdigest(), size_bytes=len(payload))
    content[runtime.url] = payload
    tool_payload = b"synthetic pinned raw extractor"
    tool = EngineComponent("7zip", "7zip", "https://fixture.invalid/7zr.exe",
        hashlib.sha256(tool_payload).hexdigest(), len(tool_payload), "MIT",
        "https://fixture.invalid/license", "extractor", "runtime/tools/7zip", False,
        ("sdcpp",), "runtime_library", version="1.0")
    content[tool.url] = tool_payload
    # Deliberately put the tool last. Installation must bootstrap the admitted
    # extractor before any7z archive while preserving the reviewed plan identity.
    manifest = make_manifest((runtime, *plan.components[1:], tool))
    plan = build_engine_plan(manifest, "sdcpp", plan.hardware, variant="vulkan")
    runner = SevenRunner()
    store = EngineInstallStore(tmp_path, archive_runner=runner, proof_disk_probe=lambda _: 1024**3)
    transport = RoutingTransport(content)
    installer = EngineInstaller(store, EngineDownloader(store, transport), disk_probe=lambda _: 1024**3)
    acceptance = LicenseAcceptance(plan.digest, tuple(license.key for license in plan.licenses))
    return plan, manifest, store, installer, acceptance, transport, runner


@pytest.mark.parametrize('changed', [False, True])
def test_shared_cache_is_credited_by_hash_then_rechecked_before_install(tmp_path, changed):
    plan, manifest, store, installer, acceptance, transport = fixture(tmp_path)
    assert installer.reviewed_cache(plan) == ()
    assert not store.path('downloads').exists()
    model = next(c for c in plan.components if c.role == 'vae')
    cached = store.path(f'downloads/{model.sha256}.blob')
    cached.parent.mkdir(parents=True, exist_ok=True)
    cached.write_bytes(b'x' * model.size_bytes)
    assert installer.reviewed_cache(plan) == ()
    cached.write_bytes(transport.content[model.url])
    ids = installer.reviewed_cache(plan)
    assert ids == (model.id,)
    credited = build_engine_plan(manifest, 'sdcpp', plan.hardware, 'vulkan', cached_component_ids=ids)
    assert credited.download_bytes == plan.download_bytes - model.size_bytes
    assert credited.required_bytes == plan.required_bytes - 2 * model.size_bytes
    assert credited.digest != plan.digest and model not in credited.download_components
    assert engine_plan.plan_from_wire(engine_plan.plan_to_wire(credited)) == credited
    with pytest.raises(EnginePlanError):
        installer.install(credited, acceptance, download_consent=True)
    approved = LicenseAcceptance(credited.digest, tuple(item.key for item in credited.licenses))
    if changed:
        cached.write_bytes(b'y' * model.size_bytes)
        with pytest.raises(EngineInstallError) as exc:
            installer.install(credited, approved, download_consent=True)
        assert exc.value.code == 'cached_download_changed'
        assert not transport.requests and store.pending_plan('sdcpp', manifest=manifest) is None
    else:
        result = installer.install(credited, approved, download_consent=True)
        assert installer.inspect(credited) == result
        assert {url for url, _ in transport.requests} == {c.url for c in credited.download_components}
        assert store.selected_plan('sdcpp', 'vulkan', manifest=manifest) == credited


def test_explicit_install_exact_tree_receipt_selection_and_reuse(tmp_path):
    plan, manifest, store, installer, acceptance, transport = fixture(tmp_path)
    result = installer.install(plan, acceptance, download_consent=True)
    assert (result.root / "runtime/sdcpp/vulkan/bin/sd-cli.exe").read_bytes() == b"synthetic executable"
    assert len(result.files) == 5
    assert store.selected_plan("sdcpp", "vulkan", manifest=manifest) == plan
    assert store.pending_plan("sdcpp", manifest=manifest) is None
    assert installer.inspect(plan) == result
    request_count = len(transport.requests)
    assert installer.install(plan, acceptance, download_consent=True) == result
    assert len(transport.requests) == request_count


def test_bundled_source_stages_and_publishes_through_the_registered_reader(tmp_path, monkeypatch):
    from amika.setup import engine_resources

    service_path = tmp_path / 'bundled.py'
    service_bytes = b'inert bundled service\n'
    service_path.write_bytes(service_bytes)
    terms_path = tmp_path / 'LICENSE'
    terms_bytes = b'inert bundled terms\n'
    terms_path.write_bytes(terms_bytes)
    monkeypatch.setattr(engine_resources, '_resource_path',
                        {'bge-service': service_path, 'amika-license': terms_path}.__getitem__)
    _, components = bundled_catalog_fixture(hashlib.sha256(service_bytes).hexdigest(),
        len(service_bytes), hashlib.sha256(terms_bytes).hexdigest(), len(terms_bytes))
    sources = components[-2:]
    plan, _, store, installer, _, transport = fixture(tmp_path)
    # Exercise byte publication directly. BGE's public plan still blocks installation.
    stage_plan = replace(plan, components=sources)
    records = {source.id: worker(installer._stage_component, stage_plan, source, cancel=None,
               progress=lambda _: pytest.fail('Bundled file asked for a download')) for source in sources}
    receipt = worker(installer._publish, stage_plan, {'components': records})
    root = store.plan_path(stage_plan) / 'tree'
    assert (root / sources[0].destination).read_bytes() == service_bytes
    assert (root / sources[1].destination).read_bytes() == terms_bytes
    assert receipt['components'][sources[0].id]['source']['url'] == sources[0].url
    assert not transport.requests and not store.path('downloads').exists()
    service_path.write_bytes(b'X' * len(service_bytes))
    with pytest.raises(EngineResourceError, match='resource-changed'):
        worker(installer._publish, stage_plan, {'components': records})
    assert (root / sources[0].destination).read_bytes() == service_bytes


def test_blocked_plan_cannot_recover_or_admit_an_old_publication(tmp_path, monkeypatch):
    contract, components = bundled_catalog_fixture()
    manifest = make_manifest(components, schema_version=4, contracts=(contract,))
    plan = build_engine_plan(manifest, 'bge', EngineHardware(free_bytes=10**12), 'cpu')
    store = EngineInstallStore(tmp_path)
    installer = EngineInstaller(store)
    target = store.plan_path(plan)
    for name in ('journal.json', 'receipt.json'):
        store.write_json(target / name, {'sentinel': True})
    monkeypatch.setattr(installer, '_publish', lambda *_: pytest.fail('Published a blocked plan'))
    assert installer.recover(plan) is None
    assert installer.inspect(plan) is None
    assert not store.path('selected-bge.json').exists()
    for name in ('journal.json', 'receipt.json'):
        assert json.loads((target / name).read_bytes()) == {'sentinel': True}


@pytest.fixture
def bge_install(tmp_path, monkeypatch):
    if os.name != 'nt':
        pytest.skip('Windows managed environment and file leases')
    contract, components, inputs, _ = _data_environment_fixture(tmp_path)
    contract, components = worker(_with_bundled_bge_service, contract, components)
    manifest = make_manifest(components, schema_version=4, contracts=(contract,))
    original_role_blockers = engine_plan._role_blockers

    def candidate_role_blockers(items, engine):
        return [code for code in original_role_blockers(items, engine)
                if code != 'MEMORY_BOOTSTRAP_UNAVAILABLE']

    monkeypatch.setattr(engine_plan, '_role_blockers', candidate_role_blockers)
    plan = build_engine_plan(manifest, 'bge', EngineHardware(free_bytes=1 << 40), 'cpu')
    assert plan.ready
    source_bytes = {source.component_id: source.path.read_bytes() for source in inputs}
    source_bytes['license'] = b'Inert fixture license terms.'
    for entry in contract.model.files:
        source_bytes[entry.component_id] = (b'{}' if entry.path.endswith('.json')
            else b'Inert model weights fixture.')
    payloads = {component.url: source_bytes[component.id]
                for component in components if not component.bundled}
    store = EngineInstallStore(tmp_path / 'data')
    transport = RoutingTransport(payloads)
    installer = EngineInstaller(store, EngineDownloader(store, transport), disk_probe=lambda _: 1 << 40)
    consent = LicenseAcceptance(plan.digest, tuple(item.key for item in plan.licenses))
    checks = SimpleNamespace(verifies=[], starts=[], before_launch=None)

    def verify_child(command, *, retained_resources, **kwargs):
        request = json.loads(Path(command.arguments[5]).read_bytes())
        assert retained_resources[0].close()
        checks.verifies.append(request)
        return CommandResult(0, engine_bootstrap._canonical(
            engine_bootstrap._expected_result(request, command.arguments[7])), b'')

    def start_child(command, **kwargs):
        startup = Path(command.arguments[3]).parent
        environment = command.cwd.parent
        assert environment.parent == startup.parent and environment.is_relative_to(store.data_root)
        options = dict(zip(command.arguments[4::2], command.arguments[5::2]))
        assert command.arguments[:3] == ('-I', '-S', '-B') and options['--port'] == '0'
        model = Path(options['--model-dir']) / Path(contract.model.files[0].path).name
        with pytest.raises(OSError):
            model.write_bytes(b'exact model tree is still pinned')
        message = {'kind': 'amika_bge_ready', 'token': options['--startup-token'], 'port': 32123,
                   'revision': options['--revision'], 'device': options['--device']}
        stdout = json.dumps(message).encode('ascii') + b'\n'
        process = start_owned_process(command, backend=Backend(finish=False, output=(stdout, b'')), **kwargs)
        checks.starts.append((environment, process))
        if checks.before_launch is not None:
            checks.before_launch(process)
        return process

    monkeypatch.setattr(engine_bootstrap, 'run_owned_command', verify_child)
    monkeypatch.setattr(engine_bge_launch, 'start_owned_process', start_child)
    try:
        yield SimpleNamespace(plan=plan, store=store, installer=installer, consent=consent,
                              checks=checks, manifest=manifest, transport=transport)
    finally:
        for _, process in checks.starts:
            if process.cleanup_pending:
                process._backend.stop_allowed = True
                worker(process.stop)
        assert all(process not in retained_process_owners() for _, process in checks.starts)


def test_bge_trial_must_stop_before_selection_and_selected_bge_can_reopen(bge_install):
    fixture = bge_install
    path = fixture.store.path('selected-bge.json')
    with pytest.raises(EngineInstallError, match='not_installed'):
        worker(fixture.installer.start_bge_installation, fixture.plan, manifest=fixture.manifest)
    def before_selection(_):
        assert not path.exists()

    fixture.checks.before_launch = before_selection
    result = worker(fixture.installer.install, fixture.plan, fixture.consent, download_consent=True)
    stage, trial = fixture.checks.starts[0]
    assert stage.parent.parent == fixture.store.path('bge-work')
    assert len(fixture.checks.verifies) == 1 and worker(trial.stop) and not stage.exists()
    assert fixture.store.selected_plan('bge', manifest=fixture.manifest) == fixture.plan
    assert worker(fixture.installer.inspect, fixture.plan) == result
    fixture.checks.before_launch = None
    request_count = len(fixture.transport.requests)
    assert worker(fixture.installer.install, fixture.plan, fixture.consent, download_consent=True) == result
    assert worker(fixture.installer.recover, fixture.plan) == result
    assert len(fixture.checks.starts) == 1 and len(fixture.transport.requests) == request_count
    changed = make_manifest(fixture.manifest.components, schema_version=4,
                            contracts=fixture.manifest.contracts, warnings=('FIXTURE_CHANGED',))
    with pytest.raises(EngineInstallError, match='catalog_changed'):
        worker(fixture.installer.start_bge_installation, fixture.plan, manifest=changed)
    assert len(fixture.checks.starts) == 1
    reopened = worker(fixture.installer.start_bge_installation, fixture.plan, manifest=fixture.manifest)
    stage, process = fixture.checks.starts[1]
    try:
        assert reopened.process is process and process.running and stage.is_dir()
        assert reopened.base_url == 'http://127.0.0.1:32123'
        assert reopened.revision == fixture.plan.bootstrap_contract.model.revision
        assert len(fixture.checks.verifies) == 2
    finally:
        assert worker(reopened.close)
    assert not stage.exists() and not process.cleanup_pending


def test_bge_upgrade_keeps_previous_selection_until_new_trial_stops(bge_install):
    fixture = bge_install
    installed = worker(fixture.installer.install, fixture.plan, fixture.consent, download_consent=True)
    selected = fixture.store.path('selected-bge.json')
    before = selected.read_bytes()
    # A new catalog digest reuses the exact local artifacts and requires a new review.
    updated = make_manifest(fixture.manifest.components, schema_version=4,
                            contracts=fixture.manifest.contracts, warnings=('FIXTURE_UPGRADE',))
    plan = build_engine_plan(updated, 'bge', fixture.plan.hardware, variant='cpu')
    consent = LicenseAcceptance(plan.digest, tuple(item.key for item in plan.licenses))
    assert plan.digest != fixture.plan.digest
    backend = _Backend(fixture.store.data_root, manifest_loader=lambda: updated,
                       hardware_probe=lambda *_args, **_kwargs: fixture.plan.hardware,
                       installer_factory=lambda _: fixture.installer)
    assert worker(backend.prepare, 'bge', 'cpu', threading.Event())['digest'] == plan.digest
    assert selected.read_bytes() == before
    request_count = len(fixture.transport.requests)
    cancelled = threading.Event()

    def before_selection(_):
        assert selected.read_bytes() == before
        cancelled.set()

    fixture.checks.before_launch = before_selection
    with pytest.raises(engine_bge_launch.BgeLaunchError, match='cancelled'):
        worker(fixture.installer.install, plan, consent, download_consent=True, cancel=cancelled)
    assert fixture.store.selected_plan('bge', manifest=fixture.manifest) == fixture.plan
    assert worker(fixture.installer.inspect, fixture.plan) == installed
    assert fixture.store.pending_plan('bge', manifest=updated) == plan
    assert len(fixture.transport.requests) == request_count

    def before_recovery(_):
        assert selected.read_bytes() == before

    fixture.checks.before_launch = before_recovery
    upgraded = worker(fixture.installer.recover, plan)
    assert upgraded.plan_digest == plan.digest and upgraded.root != installed.root
    assert selected.read_bytes() != before and installed.root.is_dir()
    assert fixture.store.selected_plan('bge', manifest=updated) == plan
    assert len(fixture.transport.requests) == request_count
    fixture.checks.before_launch = None
    reopened = worker(fixture.installer.start_bge_installation, plan, manifest=updated)
    try:
        assert reopened.running and reopened.revision == fixture.plan.bootstrap_contract.model.revision
    finally:
        assert worker(reopened.close)


@pytest.mark.parametrize('interrupt', ['verification', 'cancellation', 'process_cleanup'])
def test_bge_pending_copy_recovery_never_selects_before_success(bge_install, monkeypatch, interrupt):
    fixture = bge_install
    cancelled = threading.Event()
    stop = None
    failure = EngineInstallError
    if interrupt == 'verification':
        def block_verification(*args, environment_root, **kwargs):
            nonlocal stop
            command = ProcessCommand(environment_root / 'runtime/python.exe', (), environment_root / 'runtime', {})
            process = start_owned_process(command, backend=Backend(finish=False))
            fixture.checks.starts.append((environment_root, process))
            process._backend.stop_allowed = False
            stop = process.stop
            raise EngineInstallError('verification_process', retained_owners=(process,))

        monkeypatch.setattr(engine_install, 'verify_environment', block_verification)
        code = 'verification_process'
    elif interrupt == 'cancellation':
        fixture.checks.before_launch = lambda _: cancelled.set()
        code = 'cancelled'
        failure = engine_bge_launch.BgeLaunchError
    else:
        def stop_failure(process):
            nonlocal stop
            process._backend.stop_allowed = False
            stop = process.stop
            monkeypatch.setattr(process, 'stop', lambda *_: stop(.02))

        fixture.checks.before_launch = stop_failure
        code = 'cleanup_pending'

    with pytest.raises(failure, match=code) as caught:
        worker(fixture.installer.install, fixture.plan, fixture.consent, download_consent=True, cancel=cancelled)
    stage, process = fixture.checks.starts[0]
    assert fixture.store.selected_plan('bge', manifest=fixture.manifest) is None
    assert fixture.store.pending_plan('bge', manifest=fixture.manifest) == fixture.plan
    assert worker(fixture.installer.inspect, fixture.plan) is None
    if stop is not None:
        assert caught.value.retained_owners == (process,)
        assert process.active and stage.exists()
        process._backend.stop_allowed = True
        assert worker(stop)
    assert not stage.exists() and not process.cleanup_pending
    if interrupt == 'verification':
        monkeypatch.setattr(engine_install, 'verify_environment', engine_bootstrap.verify_environment)
    fixture.checks.before_launch = None
    request_count = len(fixture.transport.requests)
    assert worker(fixture.installer.recover, fixture.plan) is not None
    assert fixture.store.selected_plan('bge', manifest=fixture.manifest) == fixture.plan
    assert worker(fixture.installer.inspect, fixture.plan) is not None
    assert len(fixture.transport.requests) == request_count


@pytest.mark.parametrize("mutation", ["download", "licenses", "digest", "blocked"])
def test_install_consent_and_current_plan_before_any_network(tmp_path, mutation):
    plan, _, store, installer, acceptance, transport = fixture(tmp_path)
    download = True
    if mutation == "download":
        download = False
    elif mutation == "licenses":
        acceptance = replace(acceptance, license_keys=())
    elif mutation == "digest":
        acceptance = replace(acceptance, plan_digest="a" * 64)
    else:
        plan = replace(plan, blockers=("forged",))
    with pytest.raises((EngineInstallError, EnginePlanError)):
        installer.install(plan, acceptance, download_consent=download)
    assert transport.requests == [] and not store.root.exists()


def test_current_volume_disk_recheck_before_storage_or_network(tmp_path):
    plan, _, store, installer, acceptance, transport = fixture(tmp_path)
    installer.disk_probe = lambda _: plan.required_bytes - 1
    with pytest.raises(EngineInstallError, match="insufficient_current_disk"):
        installer.install(plan, acceptance, download_consent=True)
    assert transport.requests == [] and not store.root.exists()


def test_interrupted_before_receipt_recovers_without_download(tmp_path, monkeypatch):
    plan, manifest, store, installer, acceptance, transport = fixture(tmp_path)
    original = store.write_json

    def interrupted(path, value, **kwargs):
        if path == store.plan_path(plan) / "receipt.json":
            raise RuntimeError("synthetic interruption")
        return original(path, value, **kwargs)

    monkeypatch.setattr(store, "write_json", interrupted)
    with pytest.raises(RuntimeError, match="synthetic interruption"):
        installer.install(plan, acceptance, download_consent=True)
    assert store.pending_plan("sdcpp", manifest=manifest) == plan
    assert installer.inspect(plan) is None
    count = len(transport.requests)
    monkeypatch.setattr(store, "write_json", original)
    result = EngineInstaller(store, disk_probe=lambda _: 0).recover(plan)
    assert result is not None and len(transport.requests) == count
    assert store.selected_plan("sdcpp", manifest=manifest) == plan


def test_restart_pending_keeps_original_disk_snapshot(tmp_path, monkeypatch):
    plan, manifest, store, installer, acceptance, transport = fixture(tmp_path)
    monkeypatch.setattr(installer.downloader, "download", lambda *a, **k: (_ for _ in ()).throw(
        EngineInstallError("synthetic_interruption")))
    with pytest.raises(EngineInstallError, match="synthetic_interruption"):
        installer.install(plan, acceptance, download_consent=True)
    new_review = build_engine_plan(manifest, "sdcpp", replace(plan.hardware, free_bytes=2 * 1024**3),
                                 variant="vulkan")
    assert new_review.digest != plan.digest
    reopened = EngineInstallStore(tmp_path)
    assert reopened.pending_plan("sdcpp", manifest=manifest) == plan
    assert EngineInstaller(reopened).recover(plan) is None
    assert transport.requests == []


def test_pending_plan_conflict_never_overwrites_other_review(tmp_path, monkeypatch):
    plan, manifest, store, installer, acceptance, _ = fixture(tmp_path)
    monkeypatch.setattr(installer.downloader, "download", lambda *a, **k: (_ for _ in ()).throw(
        EngineInstallError("synthetic_interruption")))
    with pytest.raises(EngineInstallError):
        installer.install(plan, acceptance, download_consent=True)
    changed = build_engine_plan(manifest, "sdcpp", replace(plan.hardware, free_bytes=2 * 1024**3),
                                variant="vulkan")
    consent = replace(acceptance, plan_digest=changed.digest)
    with pytest.raises(EngineInstallError, match="pending_plan_changed"):
        installer.install(changed, consent, download_consent=True)
    assert store.pending_plan("sdcpp", manifest=manifest) == plan


def test_unknown_publication_file_survives_recovery(tmp_path, monkeypatch):
    plan, _, store, installer, acceptance, _ = fixture(tmp_path)
    original = store.write_json

    def interrupted(path, value, **kwargs):
        if path == store.plan_path(plan) / "receipt.json":
            raise RuntimeError("interrupted")
        return original(path, value, **kwargs)

    monkeypatch.setattr(store, "write_json", interrupted)
    with pytest.raises(RuntimeError):
        installer.install(plan, acceptance, download_consent=True)
    monkeypatch.setattr(store, "write_json", original)
    unknown = store.plan_path(plan) / "tree/unknown.bin"
    unknown.write_bytes(b"preserve")
    with pytest.raises(EngineInstallError, match="publication_unknown_bytes"):
        installer.recover(plan)
    assert unknown.read_bytes() == b"preserve"
    assert not (store.plan_path(plan) / "receipt.json").exists()


def test_known_prefix_copy_recovery_and_unknown_prefix_preservation(tmp_path):
    source = tmp_path / "source"
    source.write_bytes(b"known bytes")
    expected = file_record(source)
    target = tmp_path / "target"
    target.write_bytes(b"known")
    _publish(source, target, expected)
    assert target.read_bytes() == source.read_bytes()
    target.write_bytes(b"bad")
    with pytest.raises(EngineInstallError, match="publication_conflict"):
        _publish(source, target, expected)
    assert target.read_bytes() == b"bad"


def test_cancel_before_install_never_downloads_or_sets_pending(tmp_path):
    plan, _, store, installer, acceptance, transport = fixture(tmp_path)
    event = threading.Event()
    event.set()
    with pytest.raises(EngineInstallError, match="cancelled"):
        installer.install(plan, acceptance, download_consent=True, cancel=event)
    assert not store.path("pending-sdcpp.json").exists() and transport.requests == []


def test_pre_append_replacement_never_receives_owned_suffix(tmp_path, monkeypatch):
    from amika.setup import engine_install
    source = tmp_path / "source"
    source.write_bytes(b"abcdefgh")
    target = tmp_path / "target"
    target.write_bytes(b"abc")
    original = engine_install.open_write

    @contextmanager
    def swap(path, **kwargs):
        if path == target and kwargs.get("append"):
            target.write_bytes(b"XYZ")
        with original(path, **kwargs) as stream:
            yield stream

    monkeypatch.setattr(engine_install, "open_write", swap)
    with pytest.raises(EngineInstallError, match="publication_conflict"):
        _publish(source, target, file_record(source))
    assert target.read_bytes() == b"XYZ"


@pytest.mark.parametrize("boundary", ["pending", "journal", "receipt"])
def test_first_authoritative_json_prefix_recovers_from_complete_intent(tmp_path, monkeypatch, boundary):
    from amika.setup import engine_store
    plan, manifest, store, installer, acceptance, transport = fixture(tmp_path)
    path = store.path("pending-sdcpp.json") if boundary == "pending" else store.plan_path(plan) / f"{boundary}.json"
    original = engine_store.open_write
    fired = False

    @contextmanager
    def interrupted(selected, **kwargs):
        nonlocal fired
        with original(selected, **kwargs) as stream:
            if selected == path and not kwargs.get("update") and not fired:
                fired = True
                stream.write(b'{"')
                raise RuntimeError("synthetic initial JSON death")
            yield stream

    monkeypatch.setattr(engine_store, "open_write", interrupted)
    with pytest.raises(RuntimeError, match="initial JSON death"):
        installer.install(plan, acceptance, download_consent=True)
    assert path.read_bytes() == b'{"'
    assert path.with_name(path.name + ".transaction").exists()
    assert store.pending_plan("sdcpp", manifest=manifest) == plan
    monkeypatch.setattr(engine_store, "open_write", original)
    if boundary == "receipt":
        count = len(transport.requests)
        restored = installer.recover(plan)
        assert len(transport.requests) == count
    else:
        assert installer.recover(plan) is None
        restored = installer.install(plan, acceptance, download_consent=True)
    assert restored is not None
    assert store.selected_plan("sdcpp", manifest=manifest) == plan
    assert not path.with_name(path.name + ".transaction").exists()


def test_seven_install_inspect_reproof_and_exact_cleanup(tmp_path):
    plan, manifest, store, installer, acceptance, transport, runner = seven_fixture(tmp_path)
    installed = installer.install(plan, acceptance, download_consent=True)
    assert transport.requests[0][0].endswith("7zr.exe")
    assert store.selected_plan("sdcpp", manifest=manifest) == plan
    before = len(runner.calls)
    assert installer.inspect(plan) == installed
    assert len(runner.calls) == before + 2
    assert (installed.root / "runtime/sdcpp/vulkan/empty").is_dir()
    assert not store.path("proof.lock").exists()
    assert list(store.path(f"proofs/{plan.digest}").iterdir()) == []


def test_seven_current_proof_disk_uses_expanded_listing_before_x(tmp_path):
    plan, _, store, installer, acceptance, _, runner = seven_fixture(tmp_path)
    installer.install(plan, acceptance, download_consent=True)
    store.proof_disk_probe = lambda _: 0
    before = len(runner.calls)
    with pytest.raises(EngineInstallError, match="insufficient_proof_disk"):
        store.inspect(plan)
    assert len(runner.calls) == before + 1 and runner.calls[-1].arguments[0] == "l"
    assert not store.path("proof.lock").exists()


def test_retained_seven_process_fences_second_store_and_keeps_source_pins(tmp_path):
    from amika.core.files import StorageError
    plan, _, store, installer, acceptance, _, runner = seven_fixture(tmp_path)
    installed = installer.install(plan, acceptance, download_consent=True)
    runner.proof_failure = "retained"
    with pytest.raises(EngineInstallError) as caught:
        store.inspect(plan)
    owner = caught.value.retained_owners[0]
    assert owner.process_owners == (runner.owner,)
    assert not owner.retry_cleanup()
    other = EngineInstallStore(tmp_path, archive_runner=runner)
    with pytest.raises(StorageError, match="Another writer"):
        other.inspect(plan)
    with pytest.raises(StorageError, match="Another writer"):
        installer.install(plan, acceptance, download_consent=True)
    if os.name == "nt":
        for component in (plan.components[0], plan.components[-1]):
            with pytest.raises(OSError):
                store.path(f"downloads/{component.sha256}.blob").write_bytes(b"changed")
    runner.owner.release_allowed = True
    assert owner.retry_cleanup()
    assert not store.path("proof.lock").exists()
    runner.proof_failure = None
    assert store.inspect(plan) == installed


def test_seven_runtime_overlay_keeps_source_directory_provenance(tmp_path):
    plan, _, store, installer, _, transport, _ = seven_fixture(tmp_path)
    payload = b"synthetic runtime library"
    component = EngineComponent("library", "Library", "https://fixture.invalid/library.bin",
        hashlib.sha256(payload).hexdigest(), len(payload), "MIT", "https://fixture.invalid/license",
        "runtime-library", "runtime/sdcpp/vulkan/shared/library.bin", True,
        ("sdcpp",), "runtime_library", variant="vulkan", version="1.0")
    manifest = make_manifest((*plan.components, component))
    reviewed = build_engine_plan(manifest, "sdcpp", plan.hardware, variant="vulkan")
    transport.content[component.url] = payload
    consent = LicenseAcceptance(reviewed.digest, tuple(license.key for license in reviewed.licenses))
    installed = installer.install(reviewed, consent, download_consent=True)
    assert (installed.root / component.destination).read_bytes() == payload
    assert (installed.root / "runtime/sdcpp/vulkan/empty").is_dir()
    assert store.inspect(reviewed) == installed


def test_proof_fence_is_rechecked_after_install_lock_acquisition(tmp_path, monkeypatch):
    from amika.core.files import StorageError
    from amika.setup import engine_store
    plan, _, store, installer, acceptance, _, runner = seven_fixture(tmp_path)
    installer.install(plan, acceptance, download_consent=True)
    paused, resume, finished = threading.Event(), threading.Event(), threading.Event()
    observations = []
    original = engine_store.writer_lock

    @contextmanager
    def interleaved(path):
        if path == store.root / "install" and threading.current_thread().name == "second-store":
            paused.set()
            assert resume.wait(5)
        with original(path):
            yield

    monkeypatch.setattr(engine_store, "writer_lock", interleaved)

    def second():
        try:
            with EngineInstallStore(tmp_path).locked():
                observations.append("entered")
        except StorageError as error:
            observations.append(error.code)
        finally:
            finished.set()

    thread = threading.Thread(target=second, name="second-store")
    # An already admitted owner can publish a proof fence while the second
    # caller holds recovery exclusion but has not acquired the install marker.
    with store.locked():
        thread.start()
        assert paused.wait(5)
        runner.proof_failure = "retained"
        with pytest.raises(EngineInstallError) as caught:
            store._receipt(plan)
        owner = caught.value.retained_owners[0]
    try:
        assert store.path("proof.lock").exists()
        resume.set()
        assert finished.wait(5)
        assert observations == ["LOCK_BUSY"]
    finally:
        resume.set()
        thread.join(5)
        runner.owner.release_allowed = True
        assert owner.retry_cleanup()


def test_proof_owner_retries_the_retained_native_writer_after_close_failure(tmp_path, monkeypatch):
    from amika.core.files import StorageError
    from amika.setup.engine_archive import ProofOwnership
    from test_engine_store import faulting_native_api
    plan, _, store, installer, acceptance, _, _ = seven_fixture(tmp_path)
    installer.install(plan, acceptance, download_consent=True)
    denied = {"handles": {}, "predicate": lambda path, access, _:
              path == store.path("proof.lock") and access & 0x40000000}
    faulting_native_api(monkeypatch, denied)
    with pytest.raises(EngineInstallError) as caught:
        store.inspect(plan)
    owner = next(item for item in caught.value.retained_owners if isinstance(item, ProofOwnership))
    assert owner.gate.owner.cleanup_pending and owner.gate.owner.marker.disposed
    assert not owner.retry_cleanup()
    assert owner.gate.owner.marker.handle is not None
    with pytest.raises(StorageError, match="Another writer"):
        EngineInstallStore(tmp_path).inspect(plan)
    denied["predicate"] = lambda *_: False
    assert owner.retry_cleanup() and not owner.gate.owner.cleanup_pending
    for retained in caught.value.retained_owners:
        assert retained.retry_cleanup()
    assert store.inspect(plan) is not None


def test_cancelled_reviewed_plan_recovery_preserves_stale_markers(tmp_path, monkeypatch):
    from amika.setup import engine_store
    plan, _, store, installer, _, transport = fixture(tmp_path)
    store.root.mkdir()
    marker = store.path("install.lock")
    raw = json.dumps({"format": 1, "pid": 123, "token": "a" * 32}).encode()
    marker.write_bytes(raw)
    cancel = threading.Event()
    cancel.set()
    monkeypatch.setattr(engine_store, "_process_is_dead", lambda _: pytest.fail("Cancelled owner probed"))
    with pytest.raises(EngineInstallError, match="cancelled"):
        installer.recover(plan, cancel=cancel)
    assert marker.read_bytes() == raw and not transport.requests
