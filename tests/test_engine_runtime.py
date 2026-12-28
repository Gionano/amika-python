"""Engine control worker ownership, consent binding and interruption fences."""

from concurrent.futures import Future
from dataclasses import replace
import hashlib
import json
from pathlib import Path
from threading import Event, get_ident
import time

import pytest
from PySide6.QtCore import QCoreApplication, QEvent
from PySide6.QtWidgets import QApplication, QWidget

from amika.setup.engine_hardware import EngineHardware
from amika.setup.engine_manifest import EngineComponent, load_default_manifest, make_manifest, read_manifest
from amika.setup.engine_plan import LicenseAcceptance, build_engine_plan, plan_to_wire
from amika.setup.engine_runtime import (EngineSettingsRuntime, EngineSettingsRuntimeError,
                                        _run_operation, plan_snapshot, retained_engine_runtimes)
from test_engine_catalog import bundled_catalog_fixture


def fixture_plan(engine='sdcpp', variant=None):
    chosen = variant or 'vulkan' if engine == 'sdcpp' else ''
    roles = ('runtime', 'diffusion', 'vae', 'text_encoder') if engine == 'sdcpp' else (
        'runtime', 'node', 'package', 'diffusion', 'vae', 'text_encoder')
    if chosen == 'cuda12':
        roles += ('runtime_library',)
    components = tuple(EngineComponent(role, role, f'https://example.test/{role}', 'a' * 64,
                       5, 'MIT', 'https://example.test/license', 'file', role + '.bin',
                       True, (engine,), role, variant=chosen if role in ('runtime', 'runtime_library') else '',
                       version='1.0') for role in roles)
    return build_engine_plan(make_manifest(components), engine,
                             EngineHardware(gpu_vendor='nvidia' if chosen == 'cuda12' else 'unknown',
                                            free_bytes=10**12), variant=variant)


def publish_fixture_installation(store, original):
    """Populate verified synthetic bytes without a network or executable launch."""
    from amika.setup.engine_install import EngineInstaller
    data = b'hello'
    digest = hashlib.sha256(data).hexdigest()
    original = build_engine_plan(make_manifest(tuple(replace(component, sha256=digest)
                                 for component in original.components)), original.engine,
                                 original.hardware, original.variant)
    class Downloader:
        def download(self, component, **kwargs):
            target = store.path(f'downloads/{component.sha256}.blob')
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
            return target
    installed = EngineInstaller(store, Downloader(), disk_probe=lambda root: 10**12).install(
        original, LicenseAcceptance(original.digest, tuple(item.key for item in original.licenses)),
        download_consent=True)
    assert installed.plan_digest == original.digest
    return original


def wait(owner, predicate=lambda value: not value.busy, timeout=2):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        owner.tick()
        if predicate(owner):
            return
        time.sleep(.002)
    owner.tick()
    assert predicate(owner)


class Installer:
    def __init__(self):
        self.calls = []

    def install(self, plan, acceptance, *, download_consent, cancel, on_progress):
        self.calls.append(('install', get_ident(), plan, acceptance, download_consent))
        on_progress({'phase': 'downloading', 'completed_bytes': 3, 'total_bytes': 5,
                     'secret': 'private worker log'})
        return {'installed': True, 'secret': 'private receipt'}

    def inspect(self, plan):
        self.calls.append(('inspect', get_ident(), plan))
        return {'installed': True}

    def recover(self, plan, *, cancel):
        self.calls.append(('recover', get_ident(), plan))
        return None


@pytest.fixture
def owners(tmp_path):
    application = QApplication.instance() or QApplication([])
    made = []

    def make(**options):
        plan = fixture_plan()
        defaults = {'manifest_loader': lambda: 'fixture',
                    'hardware_probe': lambda root, **kwargs: 'fixture',
                    'planner': lambda *args, **kwargs: plan,
                    'installer_factory': lambda root: Installer()}
        defaults.update(options)
        owner = EngineSettingsRuntime(root=tmp_path, **defaults)
        made.append(owner)
        return owner

    yield make
    for owner in made:
        assert owner.shutdown(2)
        owner.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    application.processEvents()


def review(owner, engine='sdcpp'):
    events = []
    owner.event.connect(events.append)
    owner.submit('plan', engine=engine, variant='auto')
    wait(owner)
    assert events[-1]['status'] == 'ok'
    return events[-1]['value']


@pytest.mark.parametrize('free_bytes, blockers', [(60_000_000_000, []),
                                                  (20_000_000_000, ['INSUFFICIENT_DISK'])])
def test_review_comfyui_candidate_with_original_model_pins(owners, free_bytes, blockers):
    candidate = Path(__file__).resolve().parents[1] / 'assets/managed-comfyui-candidate.json'
    manifest = read_manifest(candidate)
    installer = Installer()
    owner = owners(manifest_loader=lambda: manifest, planner=None,
                   hardware_probe=lambda root, **kwargs: EngineHardware(
                       gpu_vendor='nvidia', free_bytes=free_bytes),
                   installer_factory=lambda root: installer)

    snapshot = review(owner, 'comfyui')

    assert manifest.schema_version == 4
    assert snapshot['blockers'] == blockers
    assert snapshot['ready'] == (not blockers)
    assert not installer.calls
    default = load_default_manifest()
    model_roles = {'diffusion', 'text_encoder', 'vae'}
    assert {c.role: (c.destination, c.sha256, c.size_bytes) for c in manifest.components
            if c.role in model_roles} == {
        c.role: (c.destination, c.sha256, c.size_bytes) for c in default.components
        if c.role in model_roles and 'comfyui' in c.engines}


def test_review_comfyui_local_model_and_restore_published_disk_credit(owners, tmp_path):
    from amika.setup.engine_install import EngineInstaller
    from amika.setup.engine_store import EngineInstallStore
    from test_engine_comfyui import _fixture

    base, manifest, _ = _fixture(tmp_path)
    original = tmp_path / 'existing.gguf'
    original.write_bytes(b'diffusion')
    size = original.stat().st_size
    free = base.required_bytes - 2 * size
    store = EngineInstallStore(tmp_path)
    installer = EngineInstaller(store)
    owner = owners(manifest_loader=lambda: manifest, planner=None,
                   hardware_probe=lambda root, **kwargs: replace(base.hardware, free_bytes=free),
                   installer_factory=lambda root: installer)
    events = []
    owner.event.connect(events.append)
    owner.submit('plan', engine='comfyui', variant='auto', local_paths=(str(original),))
    wait(owner)
    snapshot = events[-1]['value']
    assert snapshot['ready'] and snapshot['local_model_ids'] == ['diffusion']
    assert snapshot['download_bytes'] == base.download_bytes - size
    assert str(original) not in json.dumps(snapshot)

    plan = build_engine_plan(manifest, 'comfyui', replace(base.hardware, free_bytes=free),
                             local_model_ids=('diffusion',))
    target = store.plan_path(plan) / 'tree/models/diffusion_models/diffusion.bin'
    target.parent.mkdir(parents=True)
    target.write_bytes(original.read_bytes())
    store.write_json(store.path('pending-comfyui.json'),
                     {'schema_version': 1, 'plan': plan_to_wire(plan)})
    free -= size
    original.unlink()
    snapshot = review(owner, 'comfyui')
    assert snapshot['ready'] and snapshot['restored']
    assert snapshot['review_hardware']['free_bytes'] == free
    assert snapshot['local_credit_bytes'] == size and snapshot['digest'] == plan.digest


def test_constructor_is_inert_and_never_touches_files(owners, tmp_path, monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError('Qt touched storage')
    with monkeypatch.context() as patch:
        for method in ('open', 'read_text', 'stat', 'exists', 'resolve', 'is_dir'):
            patch.setattr(Path, method, forbidden)
        owner = owners()
        assert not owner.busy and not owner.timer.isActive() and owner.reviewed_digest is None
    assert not list(tmp_path.iterdir())


def test_all_work_is_off_qt_and_public_events_project_only_admitted_fields(owners):
    calls, events, installer = [], [], Installer()
    plan = fixture_plan()

    def manifest():
        calls.append(get_ident())
        return 'fixture'

    def hardware(root, *, cancel):
        calls.append(get_ident())
        return 'fixture'

    def planner(*args, **kwargs):
        calls.append(get_ident())
        return plan

    def factory(root):
        calls.append(get_ident())
        return installer

    owner = owners(manifest_loader=manifest, hardware_probe=hardware, planner=planner,
                   installer_factory=factory)
    owner.event.connect(events.append)
    wire = review(owner)
    owner.submit('install', plan_digest=wire['digest'],
                 accepted_license_keys=tuple(item['key'] for item in wire['licenses']),
                 download_consent=True)
    wait(owner)
    assert events[-1]['value']['installed'] is True
    assert 'private' not in repr(events) and 'https://example.test/runtime' not in repr(events)
    assert installer.calls[0][3].plan_digest == wire['digest'] and installer.calls[0][4] is True
    for operation in ('inspect', 'recover'):
        owner.submit(operation, plan_digest=wire['digest'])
        wait(owner)
        assert events[-1]['operation'] == operation and events[-1]['status'] == 'ok'
    assert events[-1]['value']['installed'] is False
    assert all(thread != get_ident() for thread in calls)
    assert all(call[1] != get_ident() for call in installer.calls)


def test_executor_never_owns_qobject_wrapper_and_identity_precedes_result(owners):
    class ControlledExecutor:
        def submit(self, function, *args):
            self.function, self.args, self.future = function, args, Future()
            return self.future
    executor, events = ControlledExecutor(), []
    parent = QWidget()
    owner = owners(executor=executor)
    owner.setParent(parent)
    owner.event.connect(events.append)
    request = owner.submit('plan', engine='sdcpp', variant='auto')
    assert owner.parent() is None and owner in retained_engine_runtimes()
    assert executor.function is _run_operation and not any(item is owner for item in executor.args)
    assert not events
    executor.future.set_result(executor.function(*executor.args))
    wait(owner)
    assert events[-1]['request_id'] == request and owner not in retained_engine_runtimes()
    parent.deleteLater()


def test_cancelled_plan_cannot_enable_install_or_publish_late_success(owners):
    entered, release = Event(), Event()

    def hardware(root, *, cancel):
        entered.set()
        assert release.wait(2)
        return 'fixture'

    owner, events = owners(hardware_probe=hardware), []
    owner.event.connect(events.append)
    request = owner.submit('plan', engine='sdcpp', variant='auto')
    assert entered.wait(1)
    try:
        assert owner.cancel() and owner.busy and owner.work_pending
        assert owner in retained_engine_runtimes()
        assert events[-1]['request_id'] == request and events[-1]['status'] == 'cancelled'
    finally:
        release.set()
    wait(owner)
    assert len(events) == 1 and owner.reviewed_digest is None
    with pytest.raises(EngineSettingsRuntimeError) as error:
        owner.submit('inspect', plan_digest='a' * 64)
    assert error.value.code == 'PLAN_REQUIRED'


def test_cancelled_install_keeps_actual_owner_and_requires_explicit_inspection(owners):
    entered, release = Event(), Event()

    class HeldInstaller(Installer):
        def install(self, plan, acceptance, *, download_consent, cancel, on_progress):
            entered.set()
            assert release.wait(2)
            return {'installed': True}

    installer, events = HeldInstaller(), []
    owner = owners(installer_factory=lambda root: installer)
    wire = review(owner)
    owner.event.connect(events.append)
    owner.submit('install', plan_digest=wire['digest'],
                 accepted_license_keys=tuple(item['key'] for item in wire['licenses']),
                 download_consent=True)
    assert entered.wait(1)
    try:
        assert owner.cancel()
        with pytest.raises(EngineSettingsRuntimeError) as error:
            owner.submit('recover', plan_digest=wire['digest'])
        assert error.value.code == 'BUSY'
    finally:
        release.set()
    wait(owner)
    assert len(events) == 1 and events[0]['status'] == 'cancelled'
    owner.submit('inspect', plan_digest=wire['digest'])
    wait(owner)
    assert events[-1]['value']['installed'] is True


def test_timeout_masks_completed_late_plan_using_worker_completion_clock(owners):
    clock = [0.]

    def planner(*args, **kwargs):
        clock[0] = 5.
        return fixture_plan()

    owner, events = owners(planner=planner, clock=lambda: clock[0], timeout=.5), []
    owner.event.connect(events.append)
    owner.submit('plan', engine='sdcpp', variant='auto')
    wait(owner)
    assert [event['status'] for event in events] == ['timeout']
    assert owner.reviewed_digest is None


@pytest.mark.parametrize('elapsed, expected', [(1801, 'ok'), (25 * 60 * 60, 'timeout')])
def test_install_deadline_allows_reviewed_large_download_and_still_expires(owners, elapsed, expected):
    clock = [0.]
    initial = fixture_plan()
    large = replace(initial.components[0], size_bytes=2_271_145_830)
    manifest = make_manifest((large, *initial.components[1:]))
    plan = build_engine_plan(manifest, initial.engine, initial.hardware, initial.variant)

    class SlowInstaller(Installer):
        def install(self, plan, acceptance, *, download_consent, cancel, on_progress):
            clock[0] = elapsed
            return {'installed': True}

    owner = owners(planner=lambda *args, **kwargs: plan,
                   installer_factory=lambda root: SlowInstaller(), clock=lambda: clock[0])
    events = []
    owner.event.connect(events.append)
    wire = review(owner)
    owner.submit('install', plan_digest=wire['digest'],
                 accepted_license_keys=tuple(item['key'] for item in wire['licenses']),
                 download_consent=True)
    wait(owner)
    assert events[-1]['operation'] == 'install' and events[-1]['status'] == expected


def test_closed_held_install_is_retained_and_never_publishes_success(owners):
    entered, release = Event(), Event()

    class HeldInstaller(Installer):
        def install(self, *args, **kwargs):
            entered.set()
            assert release.wait(2)
            return {'installed': True}

    owner, events = owners(installer_factory=lambda root: HeldInstaller()), []
    wire = review(owner)
    owner.event.connect(events.append)
    owner.submit('install', plan_digest=wire['digest'],
                 accepted_license_keys=tuple(item['key'] for item in wire['licenses']),
                 download_consent=True)
    assert entered.wait(1)
    try:
        assert not owner.close() and owner.closed and owner in retained_engine_runtimes()
    finally:
        release.set()
    wait(owner)
    assert [event['status'] for event in events] == ['cancelled']
    assert owner not in retained_engine_runtimes()


def test_retained_cleanup_allows_recovery_after_actual_work_ends(owners):
    cleanup_threads = []

    class Cleanup:
        def retry_cleanup(self):
            cleanup_threads.append(get_ident())
            return True
    cleanup = Cleanup()

    class BrokenInstaller(Installer):
        def install(self, *args, **kwargs):
            error = RuntimeError('private error')
            error.retained_owners = (cleanup,)
            raise error

    owner, events = owners(installer_factory=lambda root: BrokenInstaller()), []
    wire = review(owner)
    owner.event.connect(events.append)
    owner.submit('install', plan_digest=wire['digest'],
                 accepted_license_keys=tuple(item['key'] for item in wire['licenses']),
                 download_consent=True)
    wait(owner, lambda value: not value.work_pending)
    assert owner.busy and owner.retained_owners == (cleanup,)
    with pytest.raises(EngineSettingsRuntimeError) as error:
        owner.submit('plan', engine='sdcpp', variant='auto')
    assert error.value.code == 'BUSY'
    owner.submit('recover', plan_digest=wire['digest'])
    wait(owner)
    assert events[-1]['status'] == 'ok'
    assert cleanup_threads and cleanup_threads[0] != get_ident()


@pytest.mark.parametrize('payload,code', [
    ({'plan_digest': 'b' * 64, 'accepted_license_keys': (), 'download_consent': True}, 'STALE_PLAN'),
    ({'plan_digest': 'a' * 64, 'accepted_license_keys': (), 'download_consent': False}, 'DOWNLOAD_CONSENT_REQUIRED'),
    ({'plan_digest': 'a' * 64, 'accepted_license_keys': ('b' * 64, 'b' * 64), 'download_consent': True}, 'INVALID_REQUEST'),
    ({'plan_digest': 'a' * 64, 'accepted_license_keys': (), 'download_consent': 1}, 'INVALID_REQUEST'),
])
def test_install_rejects_stale_consent_and_invalid_lexical_requests(owners, payload, code):
    owner = owners()
    wire = review(owner)
    if code != 'STALE_PLAN':
        payload['plan_digest'] = wire['digest']
    with pytest.raises(EngineSettingsRuntimeError) as error:
        owner.submit('install', **payload)
    assert error.value.code == code and not owner.busy


def test_public_plan_projection_rejects_spoofed_license_urls(owners):
    plan = fixture_plan()
    changed = replace(plan, licenses=(replace(plan.licenses[0],
                                             url='https://user:password@example.test/license'),))
    with pytest.raises(ValueError):
        plan_snapshot(changed)


def test_native_review_reads_exact_bundled_terms_and_fails_on_tampering(owners, tmp_path,
                                                                    monkeypatch):
    from amika.setup import engine_resources

    raw = b'Exact fixture license terms\r\n'
    path = tmp_path / 'LICENSE'
    path.write_bytes(raw)
    monkeypatch.setattr(engine_resources, '_resource_path', {'amika-license': path}.__getitem__)
    contract, components = bundled_catalog_fixture(terms_sha256=hashlib.sha256(raw).hexdigest(),
                                                   terms_size=len(raw))
    manifest = make_manifest(components, schema_version=4, contracts=(contract,))
    hardware = EngineHardware(free_bytes=10**12)
    plan = build_engine_plan(manifest, 'bge', hardware, 'cpu')
    installer = Installer()
    owner = owners(hardware_probe=lambda *args, **kwargs: hardware,
                   planner=lambda *args, **kwargs: plan, installer_factory=lambda root: installer)
    value = review(owner, 'bge')
    assert any(item.get('bundled_terms') == raw.decode() for item in value['licenses'])
    assert not value['ready'] and not installer.calls
    path.write_bytes(b'X' * len(raw))
    events = []
    owner.event.connect(events.append)
    owner.submit('plan', engine='bge', variant='auto')
    wait(owner)
    assert events[-1]['status'] == 'failed' and owner.reviewed_digest is None


@pytest.mark.parametrize('engine', ['comfyui', 'sdcpp', 'bge'])
def test_default_catalog_ids_are_projected_without_downloads(engine):
    plan = build_engine_plan(load_default_manifest(), engine, EngineHardware(free_bytes=10**12))
    wire = plan_snapshot(plan)
    assert wire['engine'] == engine and wire['digest'] == plan.digest
    assert [item['id'] for item in wire['components']] == [item.id for item in plan.components]
    if engine == 'sdcpp':
        assert wire['variant'] == 'vulkan'
    elif engine == 'comfyui':
        assert wire['ready'] and len(wire['licenses']) == 42
    else:
        assert not wire['ready'] and wire['blockers']


@pytest.mark.parametrize('engine,roles,blocker', [
    ('comfyui', ('runtime', 'node', 'package', 'diffusion', 'vae', 'text_encoder'),
     'COMFYUI_BOOTSTRAP_UNAVAILABLE'),
    ('bge', ('interpreter', 'package', 'embedding', 'service'), 'MEMORY_BOOTSTRAP_UNAVAILABLE'),
])
def test_complete_role_catalog_cannot_admit_unimplemented_environment_setup(owners, engine, roles, blocker):
    components = tuple(EngineComponent(role, role, f'https://example.test/{role}', 'a' * 64,
                       5, 'MIT', 'https://example.test/license', 'file', role + '.bin',
                       True, (engine,), role, version='1.0') for role in roles)
    plan = build_engine_plan(make_manifest(components), engine, EngineHardware(free_bytes=10**12))
    installer = Installer()
    owner, events = owners(planner=lambda *args, **kwargs: plan,
                          installer_factory=lambda root: installer), []
    value = review(owner, engine)
    owner.event.connect(events.append)
    assert value['blockers'] == [blocker] and not value['ready']
    owner.submit('install', plan_digest=value['digest'],
                 accepted_license_keys=tuple(item['key'] for item in value['licenses']),
                 download_consent=True)
    wait(owner)
    assert events[-1]['code'] == 'PLAN_BLOCKED' and not installer.calls


def test_planner_cannot_redirect_requested_engine_or_mutate_reviewed_metadata(owners):
    events = []
    owner = owners(planner=lambda *args, **kwargs: fixture_plan('sdcpp', 'vulkan'))
    owner.event.connect(events.append)
    owner.submit('plan', engine='comfyui', variant='auto')
    wait(owner)
    assert events[-1]['code'] == 'PROTOCOL' and owner.reviewed_digest is None


@pytest.mark.parametrize('engine,variant', [({}, 'auto'), ('comfyui', []), (None, 'auto')])
def test_unhashable_plan_fields_fail_with_safe_lexical_error(owners, engine, variant):
    owner = owners()
    with pytest.raises(EngineSettingsRuntimeError) as error:
        owner.submit('plan', engine=engine, variant=variant)
    assert error.value.code == 'INVALID_REQUEST'


def test_unhashable_license_acceptance_fails_before_any_worker(owners):
    owner = owners()
    value = review(owner)
    with pytest.raises(EngineSettingsRuntimeError) as error:
        owner.submit('install', plan_digest=value['digest'], accepted_license_keys=({},),
                     download_consent=True)
    assert error.value.code == 'INVALID_REQUEST' and not owner.busy


@pytest.mark.parametrize('pointer', ['pending', 'selected'])
def test_explicit_review_preserves_restart_plan_despite_changed_free_disk(owners, tmp_path, pointer):
    from amika.setup.engine_install import EngineInstaller
    from amika.setup.engine_store import EngineInstallStore
    original = fixture_plan()
    store = EngineInstallStore(tmp_path)
    path = store.path(f'{pointer}-sdcpp.json')
    if pointer == 'selected':
        original = publish_fixture_installation(store, original)
    else:
        store.write_json(path, {'schema_version': 1, 'plan': plan_to_wire(original)})
    prior = path.read_bytes()
    current_hardware = replace(original.hardware, free_bytes=original.hardware.free_bytes - 1024)
    owner = owners(manifest_loader=lambda: make_manifest(original.components),
                   hardware_probe=lambda root, **kwargs: current_hardware,
                   planner=build_engine_plan,
                   installer_factory=lambda root: EngineInstaller(store))
    wire = review(owner)
    assert wire['digest'] == original.digest and wire['restored'] is True
    assert wire['hardware']['free_bytes'] == original.hardware.free_bytes
    assert wire['review_hardware']['free_bytes'] == current_hardware.free_bytes
    assert path.read_bytes() == prior
    owner.submit('inspect', plan_digest=wire['digest'])
    wait(owner)


@pytest.mark.parametrize('pointer', ['pending', 'selected'])
def test_sd_catalog_upgrade_reviews_new_plan_only_after_previous_install_committed(owners, tmp_path, pointer):
    from amika.setup.engine_install import EngineInstaller
    from amika.setup.engine_store import EngineInstallStore

    store = EngineInstallStore(tmp_path)
    path = store.path(f'{pointer}-sdcpp.json')
    old = fixture_plan()
    if pointer == 'selected':
        old = publish_fixture_installation(store, old)
    else:
        store.write_json(path, {'schema_version': 1, 'plan': plan_to_wire(old)})
    before = path.read_bytes()
    owner = owners(manifest_loader=load_default_manifest, hardware_probe=lambda *a, **kw: old.hardware,
                   planner=build_engine_plan, installer_factory=lambda root: EngineInstaller(store))
    events = []
    owner.event.connect(events.append)
    owner.submit('plan', engine='sdcpp', variant='auto')
    wait(owner)
    if pointer == 'selected':
        fresh = build_engine_plan(load_default_manifest(), 'sdcpp', old.hardware)
        assert events[-1]['value']['digest'] == fresh.digest != old.digest
        assert events[-1]['value']['ready'] and not events[-1]['value']['restored']
        assert store.selected_plan('sdcpp', manifest=make_manifest(old.components)) == old
    else:
        assert events[-1]['code'] == 'STALE_PLAN' and owner.reviewed_digest is None
    assert path.read_bytes() == before


def test_fresh_hardware_blocker_preserves_previous_plan_for_recovery_only(owners, tmp_path):
    from amika.setup.engine_install import EngineInstaller
    from amika.setup.engine_store import EngineInstallStore
    original = fixture_plan()
    store = EngineInstallStore(tmp_path)
    store.write_json(store.path('pending-sdcpp.json'),
                     {'schema_version': 1, 'plan': plan_to_wire(original)})
    current = replace(original.hardware, windows_build=10000)
    owner = owners(manifest_loader=lambda: make_manifest(original.components),
                   hardware_probe=lambda root, **kwargs: current,
                   planner=build_engine_plan, installer_factory=lambda root: EngineInstaller(store))
    wire = review(owner)
    assert wire['digest'] == original.digest and wire['restored'] and not wire['ready']
    assert 'WINDOWS_BUILD_UNSUPPORTED' in wire['review_blockers']
    assert not wire['blockers']


def test_previous_cuda_plan_remains_inspectable_without_current_nvidia_gpu(owners, tmp_path):
    from amika.setup.engine_store import EngineInstallStore
    components = fixture_plan('sdcpp', 'cuda12').components
    original = build_engine_plan(make_manifest(components), 'sdcpp',
                                 EngineHardware(gpu_vendor='nvidia', free_bytes=10**12), 'cuda12')
    store = EngineInstallStore(tmp_path)
    store.write_json(store.path('pending-sdcpp.json'),
                     {'schema_version': 1, 'plan': plan_to_wire(original)})
    calls = []
    class TrackingInstaller:
        def __init__(self, root):
            self.store = store
        def install(self, *args, **kwargs):
            raise AssertionError('Blocked current hardware admitted a download')
        def inspect(self, plan):
            calls.append(('inspect', plan.digest))
            return None
        def recover(self, plan, *, cancel):
            calls.append(('recover', plan.digest))
            return None
    current = replace(original.hardware, gpu_vendor='any', free_bytes=10**12 - 1024)
    owner, events = owners(manifest_loader=lambda: make_manifest(components),
                          hardware_probe=lambda root, **kwargs: current,
                          planner=build_engine_plan, installer_factory=TrackingInstaller), []
    owner.event.connect(events.append)
    owner.submit('plan', engine='sdcpp', variant='auto')
    wait(owner)
    wire = events[-1]['value']
    assert wire['digest'] == original.digest and wire['variant'] == 'cuda12'
    assert 'NVIDIA_GPU_REQUIRED' in wire['review_blockers'] and not wire['ready']
    owner.submit('install', plan_digest=wire['digest'],
                 accepted_license_keys=tuple(item['key'] for item in wire['licenses']),
                 download_consent=True)
    wait(owner)
    assert events[-1]['code'] == 'PLAN_BLOCKED'
    for operation in ('inspect', 'recover'):
        owner.submit(operation, plan_digest=wire['digest'])
        wait(owner)
        assert events[-1]['status'] == 'ok'
    assert calls == [('inspect', original.digest), ('recover', original.digest)]


def test_hardware_cleanup_can_be_explicitly_retried_without_a_reviewed_plan(owners):
    threads = []
    class Cleanup:
        def retry_cleanup(self):
            threads.append(get_ident())
            return True
    cleanup = Cleanup()
    def hardware(root, **kwargs):
        error = RuntimeError('private query error')
        error.retained_owners = (cleanup,)
        raise error
    owner, events = owners(hardware_probe=hardware), []
    owner.event.connect(events.append)
    owner.submit('plan', engine='sdcpp', variant='auto')
    wait(owner, lambda value: not value.work_pending)
    assert owner.busy and owner.reviewed_digest is None
    with pytest.raises(EngineSettingsRuntimeError) as error:
        owner.submit('recover_review', engine='sdcpp', variant='auto')
    assert error.value.code == 'BUSY'
    owner.submit('cleanup')
    wait(owner)
    assert events[-1]['operation'] == 'cleanup' and events[-1]['status'] == 'ok'
    assert threads and threads[0] != get_ident()


def test_process_cleanup_error_keeps_exact_owner_for_worker_side_retry(owners):
    from amika.setup.engine_process import EngineProcessError
    threads = []
    class ProcessOwner:
        cleanup_pending = True
        def retry_cleanup(self):
            threads.append(get_ident())
            self.cleanup_pending = False
            return True
    process = ProcessOwner()
    def hardware(root, **kwargs):
        raise EngineProcessError('cleanup_pending', process)
    owner, events = owners(hardware_probe=hardware), []
    owner.event.connect(events.append)
    owner.submit('plan', engine='sdcpp', variant='auto')
    wait(owner, lambda value: not value.work_pending)
    assert events[-1]['code'] == 'CLEANUP' and owner.retained_owners == (process,)
    owner.submit('cleanup')
    wait(owner)
    assert threads and threads[0] != get_ident() and not process.cleanup_pending


def test_native_process_stop_protocol_releases_only_its_exact_owned_handles(owners):
    from amika.setup.engine_process import EngineProcessError, OwnedEngineProcess, retained_process_owners
    calls = []
    class Backend:
        def terminate_job(self, handle):
            calls.append(('terminate_job', handle, get_ident()))
            assert handle == 'owned-job'
        def active_count(self, handle):
            assert handle == 'owned-job'
            return 0
        def wait(self, handle, timeout):
            assert handle == 'owned-child'
            return True
        def exit_code(self, handle):
            assert handle == 'owned-child'
            return 0
        def close(self, handle):
            calls.append(('close', handle, get_ident()))
            return True
    process = OwnedEngineProcess(Backend(), 1024, ())
    process._handles.update(process='owned-child', job='owned-job')
    # Injected handles represent completed admitted startup, with no callback in flight.
    process._starting = False
    process._retain()
    def hardware(root, **kwargs):
        raise EngineProcessError('cleanup_pending', process)
    owner = owners(hardware_probe=hardware)
    owner.submit('plan', engine='sdcpp', variant='auto')
    wait(owner, lambda value: not value.work_pending)
    assert owner.retained_owners == (process,) and process in retained_process_owners()
    owner.submit('cleanup')
    wait(owner)
    assert not process.cleanup_pending and process not in retained_process_owners()
    assert [item[:2] for item in calls] == [('terminate_job', 'owned-job'),
                                         ('close', 'owned-child'), ('close', 'owned-job')]
    assert all(item[2] != get_ident() for item in calls)


@pytest.mark.parametrize('pointer', ['pending', 'selected'])
def test_explicit_recovery_reopens_original_restart_plan_without_replay(owners, tmp_path, monkeypatch, pointer):
    from amika.setup import engine_store
    from amika.setup.engine_store import EngineInstallStore
    original = fixture_plan('sdcpp', 'cuda12')
    store = EngineInstallStore(tmp_path)
    if pointer == 'selected':
        original = publish_fixture_installation(store, original)
    else:
        store.write_json(store.path('pending-sdcpp.json'),
                         {'schema_version': 1, 'plan': plan_to_wire(original)})
    pointer_path = store.path(f'{pointer}-sdcpp.json')
    pointer_bytes = pointer_path.read_bytes()
    unknown = store.path('staging/inert-unknown.bin')
    unknown.parent.mkdir(parents=True, exist_ok=True)
    unknown.write_bytes(b'preserve unknown ownership')
    lock_bytes = json.dumps({'format': 1, 'pid': 424242, 'token': 'd' * 32}).encode('ascii')
    for name in ('install.lock', 'proof.lock'):
        store.path(name).write_bytes(lock_bytes)
    threads, calls = [], []
    def dead(pid):
        threads.append(get_ident())
        assert pid == 424242
        return True
    monkeypatch.setattr(engine_store, '_process_is_dead', dead)
    class NoReplayInstaller:
        def __init__(self, root):
            self.store = store
        def install(self, *args, **kwargs):
            raise AssertionError('Recovery replayed installation')
        def recover(self, *args, **kwargs):
            raise AssertionError('Review recovery replayed publication')
        def inspect(self, *args, **kwargs):
            raise AssertionError('Review recovery replayed receipt admission')
    current = replace(original.hardware, gpu_vendor='any', free_bytes=original.hardware.free_bytes - 1024)
    def hardware(root, *, cancel):
        calls.append(('hardware', get_ident()))
        return current
    owner, events = owners(manifest_loader=lambda: make_manifest(original.components),
                          hardware_probe=hardware, planner=build_engine_plan,
                          installer_factory=NoReplayInstaller), []
    owner.event.connect(events.append)
    owner.submit('plan', engine='sdcpp', variant='auto')
    wait(owner)
    assert events[-1]['status'] == 'failed' and events[-1]['code'] == 'LOCK_BUSY'
    assert owner.reviewed_digest is None
    assert all(store.path(name).read_bytes() == lock_bytes for name in ('install.lock', 'proof.lock'))
    request = owner.submit('recover_review', engine='sdcpp', variant='auto')
    wait(owner)
    assert events[-1]['request_id'] == request and events[-1]['status'] == 'ok'
    value = events[-1]['value']
    assert value['kind'] == 'plan' and value['digest'] == original.digest
    assert value['variant'] == 'cuda12' and value['restored'] and not value['ready']
    assert value['hardware']['free_bytes'] == original.hardware.free_bytes
    assert value['review_hardware']['free_bytes'] == current.free_bytes
    assert 'NVIDIA_GPU_REQUIRED' in value['review_blockers']
    assert owner.reviewed_digest == original.digest and pointer_path.read_bytes() == pointer_bytes
    assert unknown.read_bytes() == b'preserve unknown ownership'
    assert not store.path('install.lock').exists() and not store.path('proof.lock').exists()
    assert threads and all(thread != get_ident() for thread in threads)
    assert all(thread != get_ident() for _, thread in calls)


@pytest.mark.parametrize('kind,expected', [('live', 'LOCK_BUSY'), ('unknown', 'LOCK_UNKNOWN')])
def test_explicit_recovery_preserves_live_or_unknown_lock_before_hardware(owners, tmp_path, monkeypatch, kind, expected):
    from amika.setup import engine_store
    from amika.setup.engine_install import EngineInstaller
    from amika.setup.engine_store import EngineInstallStore
    store = EngineInstallStore(tmp_path)
    store.root.mkdir()
    raw = json.dumps({'format': 1, 'pid': 424242, 'token': 'd' * 32}).encode() if kind == 'live' else b'unknown owner bytes'
    path = store.path('proof.lock')
    path.write_bytes(raw)
    monkeypatch.setattr(engine_store, '_process_is_dead', lambda pid: False)
    def hardware(*args, **kwargs):
        raise AssertionError('Unadmitted recovery proceeded to hardware work')
    owner, events = owners(hardware_probe=hardware,
                          installer_factory=lambda root: EngineInstaller(store)), []
    owner.event.connect(events.append)
    owner.submit('recover_review', engine='sdcpp', variant='auto')
    wait(owner)
    assert events[-1]['status'] == 'failed' and events[-1]['code'] == expected
    assert owner.reviewed_digest is None and path.read_bytes() == raw


def held_recovery_fixture(entered, release, tokens, threads):
    class Store:
        def recover_locks(self, *, cancel):
            tokens.append(cancel)
            threads.append(get_ident())
            entered.set()
            assert release.wait(2)
        def pending_plan(self, *args, **kwargs):
            return None
        def selected_plan(self, *args, **kwargs):
            return None
    class RecoveryInstaller(Installer):
        def __init__(self):
            super().__init__()
            self.store = Store()
    return RecoveryInstaller()


@pytest.mark.parametrize('action', ['cancel', 'close'])
def test_interrupted_recovery_retains_worker_and_never_publishes_late_review(owners, action):
    entered, release, tokens, threads = Event(), Event(), [], []
    installer = held_recovery_fixture(entered, release, tokens, threads)
    def hardware(*args, **kwargs):
        raise AssertionError('Cancelled recovery replayed hardware review')
    owner, events = owners(hardware_probe=hardware, installer_factory=lambda root: installer), []
    owner.event.connect(events.append)
    request = owner.submit('recover_review', engine='sdcpp', variant='auto')
    assert entered.wait(1)
    try:
        assert owner.cancel() if action == 'cancel' else not owner.close()
        assert tokens[0].is_set() and owner.work_pending and owner in retained_engine_runtimes()
        with pytest.raises(EngineSettingsRuntimeError) as error:
            owner.submit('recover_review', engine='sdcpp', variant='auto')
        assert error.value.code == ('BUSY' if action == 'cancel' else 'CLOSED')
    finally:
        release.set()
    wait(owner)
    finals = [event for event in events if event['status'] != 'progress']
    assert len(finals) == 1 and finals[0]['request_id'] == request and finals[0]['status'] == 'cancelled'
    assert owner.reviewed_digest is None and not installer.calls
    assert threads[0] != get_ident()


def test_recovery_deadline_masks_even_already_completed_review(owners):
    clock, installer = [0.], Installer()
    class Store:
        def recover_locks(self, *, cancel):
            clock[0] = 5.
        def pending_plan(self, *args, **kwargs):
            return None
        def selected_plan(self, *args, **kwargs):
            return None
    installer.store = Store()
    owner, events = owners(installer_factory=lambda root: installer,
                          clock=lambda: clock[0], timeout=.5), []
    owner.event.connect(events.append)
    owner.submit('recover_review', engine='sdcpp', variant='auto')
    wait(owner)
    finals = [event for event in events if event['status'] != 'progress']
    assert [event['status'] for event in finals] == ['timeout']
    assert owner.reviewed_digest is None and not installer.calls


@pytest.mark.parametrize('payload', [
    {'engine': {}, 'variant': 'auto'}, {'engine': 'sdcpp', 'variant': []},
    {'engine': 'sdcpp', 'variant': 'auto', 'download_consent': True},
    {'engine': 'sdcpp', 'variant': 'cpu'}, {'engine': 'comfyui', 'variant': 'cuda12'},
    {'engine': 'bge', 'variant': 'vulkan'},
])
def test_recovery_choice_admission_never_accepts_install_consent(owners, payload):
    owner = owners()
    with pytest.raises(EngineSettingsRuntimeError) as error:
        owner.submit('recover_review', **payload)
    assert error.value.code == 'INVALID_REQUEST' and not owner.busy


def test_transfer_totals_keep_verified_bytes_and_exclude_resumed_prefix_from_speed():
    from amika.setup.engine_runtime import TransferProgress

    plan = fixture_plan()
    first, second = plan.download_components[:2]
    clock = iter([10., 11., 12., 13., 14.])
    transfer = TransferProgress(plan, lambda: next(clock))

    def update(component, offset, phase='downloading'):
        return transfer.update(dict(phase=phase, component_id=component.id,
                                    downloaded_bytes=offset, total_bytes=component.size_bytes))

    assert 'bytes_per_second' not in update(first, 3)
    first_done = update(first, 5)
    assert first_done['bytes_per_second'] == 2 and first_done['eta_seconds'] == 8
    assert update(first, 5, 'verified')['downloaded_bytes'] == 5
    resumed = update(second, 1)
    assert resumed['total_bytes'] == plan.download_bytes == 20
    assert resumed['downloaded_bytes'] == 6 and 'bytes_per_second' not in resumed
    assert update(second, 4)['bytes_per_second'] == 3
    restarted = update(second, 0)
    assert restarted['downloaded_bytes'] == 5 and 'eta_seconds' not in restarted
    assert transfer.update({'phase': 'installed'})['phase'] == 'verifying'


def test_progress_is_bounded_and_drops_raw_worker_data(owners):
    entered, release = Event(), Event()

    class BurstInstaller(Installer):
        def install(self, plan, acceptance, *, download_consent, cancel, on_progress):
            for value in range(10000):
                on_progress({'phase': 'downloading', 'completed_bytes': value,
                             'total_bytes': 10000, 'raw': 'private payload'})
            entered.set()
            assert release.wait(2)
            return {'installed': True}

    owner, events = owners(installer_factory=lambda root: BurstInstaller()), []
    wire = review(owner)
    owner.event.connect(events.append)
    owner.submit('install', plan_digest=wire['digest'],
                 accepted_license_keys=tuple(item['key'] for item in wire['licenses']),
                 download_consent=True)
    assert entered.wait(1)
    try:
        assert owner._active.progress.qsize() <= 32
        owner.tick()
        assert events[-1]['status'] == 'progress'
        assert events[-1]['value']['downloaded_bytes'] == 9999
        assert 'private' not in repr(events)
    finally:
        release.set()
    wait(owner)
