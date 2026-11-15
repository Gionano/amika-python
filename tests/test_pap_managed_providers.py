"""Deterministic installed-engine/process fixtures; no providers or models run."""

import asyncio
from contextlib import contextmanager
from dataclasses import replace
import hashlib
import os
from pathlib import Path
from types import SimpleNamespace
import struct
import threading
import time
import zlib

import pytest

from amika.pap.contracts import GenerationParams, PapError
from amika.pap.providers.managed import (AdmissionLease, ComfyUiManagedProvider, JobWorkspace,
                                         ManagedSdAdmission, ManagedSdFiles, sd_files)
from amika.pap.providers.sdcpp import (SdCppProvider, build_args, cpu_fallback, help_has_flag,
                                      parse_devices, parse_progress)
from amika.setup.engine_process import CommandResult, EngineProcessError
from amika.setup.engine_store import EngineInstallError


HELP = ('--diffusion-model --vae --llm --llm_vision -r -p -n --steps --cfg-scale '
        '-W -H -s -o --list-devices --offload-to-cpu')


def png(size=32):
    def chunk(kind, data):
        return struct.pack('>I', len(data)) + kind + data + struct.pack('>I', zlib.crc32(kind + data))
    return (b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', size, size, 8, 2, 0, 0, 0))
            + chunk(b'IDAT', zlib.compress((b'\0' + b'\0\0\xff' * size) * size)) + chunk(b'IEND', b''))


class Lease:
    def __init__(self):
        self.closed = False

    def close(self):
        self.closed = True
        return True


class Admission:
    def __init__(self, root):
        root.mkdir(exist_ok=True)
        binary = root / 'sd-cli.exe'
        binary.write_bytes(b'fixture only, never executed')
        self.files = ManagedSdFiles(binary, root / 'diffusion.gguf', root / 'vae.safetensors',
                                    root / 'text.gguf', root / 'vision.gguf', 'a' * 64, 'vulkan')
        self.failure = None
        self.entered = threading.Event()
        self.hold = None
        self.leases = []
        self.calls = 0

    def acquire(self, cancel):
        self.calls += 1
        self.entered.set()
        if self.hold is not None:
            self.hold.wait(3)
        if cancel.is_set():
            raise PapError('CANCELLED')
        if self.failure is not None:
            raise PapError(self.failure)
        lease = Lease()
        self.leases.append(lease)
        return lease, self.files


class FixtureProcess:
    def __init__(self, command, fixture, resources):
        self.command, self.fixture, self.resources = command, fixture, tuple(resources)
        self.closed = False
        self.cleanup_pending = True
        self.active = True
        self.started = threading.Event()
        self.generation = '-o' in command.arguments

    @property
    def log_tail(self):
        return b'', b'loading private path\n4/12 steps\n'

    def stop(self, timeout_seconds=5):
        if not self.fixture.cleanup_allowed:
            return False
        self.closed, self.active, self.cleanup_pending = True, False, False
        for resource in self.resources:
            resource.close()
        return True

    def run(self, timeout_seconds, cancel=None):
        self.started.set()
        if self.generation:
            if self.fixture.partial_before_cancel:
                Path(self.command.arguments[-1]).write_bytes(b'owned incomplete PNG')
            self.fixture.generation_started.set()
            end = time.monotonic() + self.fixture.delay
            while time.monotonic() < end:
                if cancel.is_set():
                    self.stop()
                    raise EngineProcessError('cancelled', self)
                time.sleep(0.005)
            if self.fixture.unknown_file:
                Path(self.command.environment['TEMP'], 'unknown.bin').write_bytes(b'preserve')
            if self.fixture.output is not None:
                Path(self.command.arguments[-1]).write_bytes(self.fixture.output)
            output = self.fixture.generation_output
        elif self.command.arguments == ('--help',):
            output = self.fixture.help.encode()
        else:
            output = self.fixture.devices.encode()
        if not self.stop():
            raise EngineProcessError('cleanup_pending', self)
        return CommandResult(self.fixture.exit_code, output, b'')


class ProcessFactory:
    def __init__(self):
        self.help, self.devices = HELP, 'Vulkan device 0: Synthetic fixture'
        self.output, self.generation_output = png(), b'4/12 steps\n'
        self.delay = 0
        self.exit_code = 0
        self.cleanup_allowed = True
        self.unknown_file = False
        self.partial_before_cancel = False
        self.generation_started = threading.Event()
        self.processes = []
        self.fail_start = False

    def __call__(self, command, *, max_output_bytes, retained_resources, cancel, deadline):
        assert max_output_bytes == 1024 * 1024
        assert not cancel.is_set() and deadline > time.monotonic()
        process = FixtureProcess(command, self, retained_resources)
        self.processes.append(process)
        if self.fail_start:
            raise EngineProcessError('spawn', process)
        return process


def make_provider(root, **kwargs):
    admission, factory = Admission(root / 'installed'), ProcessFactory()
    config = {'managed_prepare_timeout_s': 1, 'job_timeout_s': 1, 'cleanup_timeout_s': 0.1}
    config.update(kwargs.pop('config', {}))
    provider = SdCppProvider(config, data_root=root, admission=admission, process_start=factory,
                             **kwargs)
    return provider, admission, factory


def run(scenario):
    return asyncio.run(scenario)


def test_constructor_does_not_read_installations_or_start_processes(tmp_path):
    def forbidden(*args, **kwargs):
        pytest.fail('inert constructor performed I/O')
    provider = SdCppProvider({}, data_root=tmp_path / 'not-created', store_factory=forbidden,
                             process_start=forbidden, manifest_loader=forbidden)
    assert not provider.halted and not provider.retained_owners
    assert not (tmp_path / 'not-created').exists()


def test_managed_comfyui_is_explicit_dependency_gate_and_never_launches():
    async def scenario():
        provider = ComfyUiManagedProvider({})
        assert provider.reason == 'COMFYUI_DEPENDENCY_CATALOG_REQUIRED'
        with pytest.raises(PapError, match='unavailable'):
            await provider.prepare()
        await provider.release()
    run(scenario())


@pytest.mark.parametrize('text,expected', [
    ('Vulkan device 0: Fixture', ('vulkan', 0)),
    ('CUDA 2: Fixture', ('cuda', 2)),
    ('Device 1: Fixture (CUDA)', ('cuda', 1)),
    ('found 2 Vulkan devices\nDevice 0: Fixture', ('vulkan', 0)),
    ('CUDA support: false\nno CUDA devices', (None, None)),
    ('CUDA backend initialized', (None, None)),
    ('CUDA 0 disabled', (None, None)),
])
def test_device_parser_requires_available_gpu(text, expected):
    assert parse_devices(text) == expected


@pytest.mark.parametrize('text,expected', [
    ('using CPU backend', True), ('backend=CPU', True),
    ('no GPU devices; using default backend', True),
    ('offloading VAE to CPU backend', False), ('text encoder using CPU backend', False),
    ('Vulkan device 0: Fixture', False),
])
def test_cpu_fallback_does_not_reject_allowed_offloaded_components(text, expected):
    assert cpu_fallback(text) is expected


def test_progress_never_contains_raw_output_or_unbounded_fields():
    assert parse_progress('private path\n2/12 steps') == {'phase': 'generating', 'percentage': 100 / 6}
    assert parse_progress('150%') == {'phase': 'generating', 'percentage': 100}
    assert parse_progress('1/0 or 9999999/99999999') is None
    assert not help_has_flag('--steps-extra', '--steps')
    assert help_has_flag('  --steps=<int>', '--steps')


def test_args_preserve_prompts_seed_parameters_and_safe_reference(tmp_path):
    files = Admission(tmp_path).files
    params = GenerationParams('-p malicious-looking text', '-n text', tmp_path / 'ref.png',
                              resolution=32, steps=17, cfg=2.75, seed=123)
    args = build_args(files, params, tmp_path / 'out.png', reference_path=tmp_path / 'copy.png',
                      help_text=HELP)
    assert args[args.index('-p') + 1] == ' -p malicious-looking text'
    assert args[args.index('-n') + 1] == ' -n text'
    assert args[args.index('-r') + 1] == str(tmp_path / 'copy.png')
    assert args[args.index('--steps') + 1] == '17'
    assert args[args.index('--cfg-scale') + 1] == '2.75'
    assert args[args.index('-s') + 1] == '123'
    assert '--offload-to-cpu' in args and args[-2:] == ('-o', str(tmp_path / 'out.png'))
    with pytest.raises(PapError) as failure:
        build_args(replace(files, vision_projector=None), params, tmp_path / 'out.png',
                   reference_path=tmp_path / 'copy.png', help_text=HELP)
    assert failure.value.code == 'BAD_REQUEST'


def test_prepare_and_generation_use_fresh_admission_and_owned_workspace(tmp_path):
    async def scenario():
        provider, admission, factory = make_provider(tmp_path, reference_reader=lambda *_: png())
        assert await provider.prepare() is provider
        assert admission.calls == 2 and provider.backend == 'vulkan'
        events = []
        factory.delay = 0.06
        result = await provider.generate(GenerationParams('hello', reference_image=tmp_path / 'selected.png',
                                                        resolution=32), events.append)
        assert result.data == png() and result.seed == 0
        assert admission.calls == 3 and all(lease.closed for lease in admission.leases)
        generation = factory.processes[-1].command
        assert generation.environment['TEMP'].startswith(str(tmp_path))
        assert 'PYTHONPATH' not in generation.environment and 'CUDA_PATH' not in generation.environment
        reference = Path(generation.arguments[generation.arguments.index('-r') + 1])
        assert reference.parent == Path(generation.environment['TEMP']) and not reference.exists()
        assert not Path(generation.environment['TEMP']).exists()
        assert events and all(set(event) == {'phase', 'percentage'} for event in events)
        assert not provider.retained_owners and not provider.halted
        await provider.release()
    run(scenario())


@pytest.mark.parametrize('help_text,devices', [
    (HELP.replace('--diffusion-model', ''), 'Vulkan device 0: Fixture'),
    (HELP.replace('--llm_vision', ''), 'Vulkan device 0: Fixture'),
    (HELP, 'CUDA device 0: Fixture'),
    (HELP, 'using CPU backend'),
    (HELP, 'Vulkan backend compiled; no Vulkan devices'),
])
def test_prepare_rejects_mismatched_flags_or_backend(tmp_path, help_text, devices):
    async def scenario():
        provider, admission, factory = make_provider(tmp_path)
        factory.help, factory.devices = help_text, devices
        with pytest.raises(PapError) as failure:
            await provider.prepare()
        assert failure.value.code == 'UNAVAILABLE'
        assert provider._prepared is None and all(lease.closed for lease in admission.leases)
        await provider.release()
    run(scenario())


def test_changed_receipt_after_prepare_cannot_launch_generation(tmp_path):
    async def scenario():
        provider, admission, factory = make_provider(tmp_path)
        await provider.prepare()
        admission.failure = 'UNAVAILABLE'
        count = len(factory.processes)
        with pytest.raises(PapError) as failure:
            await provider.generate(GenerationParams('hello', resolution=32))
        assert failure.value.code == 'UNAVAILABLE' and len(factory.processes) == count
        await provider.release()
    run(scenario())


@pytest.mark.parametrize('output,log', [(b'not a PNG', b''), (png(64), b''),
                                      (png(), b'using CPU backend\n')])
def test_invalid_generation_never_publishes_and_owned_bytes_are_cleaned(tmp_path, output, log):
    async def scenario():
        provider, admission, factory = make_provider(tmp_path)
        await provider.prepare()
        factory.output, factory.generation_output = output, log
        with pytest.raises(PapError):
            await provider.generate(GenerationParams('hello', resolution=32))
        assert not provider.halted
        assert all(lease.closed for lease in admission.leases)
        await provider.release()
    run(scenario())


def test_cancelled_preparation_retains_hash_worker_until_actual_completion(tmp_path):
    async def scenario():
        provider, admission, factory = make_provider(
            tmp_path, config={'managed_prepare_timeout_s': 0.05})
        admission.hold = threading.Event()
        with pytest.raises(PapError) as failure:
            await provider.prepare()
        assert failure.value.code == 'TIMEOUT' and provider.halted
        assert not factory.processes
        with pytest.raises(PapError) as cleanup:
            await provider.release()
        assert cleanup.value.code == 'CLEANUP'
        admission.hold.set()
        await asyncio.sleep(0.04)
        await provider.release()
        assert not provider.halted and not provider.retained_owners
    run(scenario())


def test_external_cancel_stops_only_active_owner_and_cannot_publish_late_image(tmp_path):
    async def scenario():
        provider, admission, factory = make_provider(tmp_path)
        await provider.prepare()
        factory.delay = 2
        task = asyncio.create_task(provider.generate(GenerationParams('hello', resolution=32)))
        await asyncio.to_thread(factory.generation_started.wait, 1)
        await provider.cancel()
        with pytest.raises(PapError) as failure:
            await task
        assert failure.value.code == 'CANCELLED'
        await provider.release()
        assert all(process.closed for process in factory.processes)
        assert all(lease.closed for lease in admission.leases)
    run(scenario())


def test_start_failure_retains_unclosed_exact_process_and_lease_for_retry(tmp_path):
    async def scenario():
        provider, admission, factory = make_provider(tmp_path)
        factory.fail_start, factory.cleanup_allowed = True, False
        with pytest.raises(PapError):
            await provider.prepare()
        assert provider.halted and not admission.leases[0].closed
        assert factory.processes[0].cleanup_pending
        factory.cleanup_allowed = True
        await provider.release()
        assert admission.leases[0].closed and not provider.retained_owners
    run(scenario())


def test_unknown_workspace_bytes_survive_cleanup_and_require_explicit_retry(tmp_path):
    async def scenario():
        provider, admission, factory = make_provider(tmp_path)
        await provider.prepare()
        factory.unknown_file = True
        with pytest.raises(PapError) as failure:
            await provider.generate(GenerationParams('hello', resolution=32))
        assert failure.value.code == 'CLEANUP' and provider.halted
        path = Path(factory.processes[-1].command.environment['TEMP']) / 'unknown.bin'
        assert path.read_bytes() == b'preserve'
        with pytest.raises(PapError) as failure:
            await provider.release()
        assert failure.value.code == 'CLEANUP' and path.read_bytes() == b'preserve'
        path.unlink()  # Fixture-owned user repair, never a production cleanup workaround.
        await provider.release()
        assert not provider.halted
    run(scenario())


def test_admission_reads_only_explicit_selected_engine_and_holds_context(tmp_path):
    plan = SimpleNamespace(engine='sdcpp', ready=True, digest='a' * 64, variant='vulkan', components=[])
    seen = []
    class Store:
        def __init__(self, root):
            assert root == tmp_path
        def selected_plan(self, engine, variant, manifest, cancel):
            seen.append((engine, variant, manifest))
            return None
    admission = ManagedSdAdmission(tmp_path, store_factory=Store, manifest_loader=lambda: 'catalog')
    with pytest.raises(PapError):
        admission.acquire(threading.Event())
    assert seen == [('sdcpp', None, 'catalog')]
    entered = []
    @contextmanager
    def context():
        entered.append(True)
        try:
            yield plan
        finally:
            entered.append(False)
    lease = AdmissionLease(context())
    assert entered == [True]
    lease.close()
    lease.close()
    assert entered == [True, False]


def test_admission_exit_failure_retries_concrete_owner_only_once():
    class Owner:
        allowed = False
        calls = 0
        def retry_cleanup(self):
            self.calls += 1
            return self.allowed
    owner, exits = Owner(), []
    failure = EngineInstallError('writer_cleanup', retained_owners=(owner,))
    @contextmanager
    def context():
        try:
            yield 'admitted'
        finally:
            exits.append(True)
            raise failure
    lease = AdmissionLease(context())
    with pytest.raises(EngineInstallError) as initial:
        lease.close()
    assert initial.value is failure and not lease.closed and owner.calls == 0
    with pytest.raises(PapError) as pending:
        lease.close()
    assert pending.value.code == 'CLEANUP' and pending.value.owners == (lease,)
    assert not lease.closed and owner.calls == 1
    owner.allowed = True
    assert lease.close() and lease.closed
    assert lease.close() and owner.calls == 2 and exits == [True]


def test_admission_cleanup_deduplicates_owners_and_preserves_partial_progress():
    class Owner:
        def __init__(self, allowed):
            self.allowed, self.calls = allowed, 0
        def close(self):
            self.calls += 1
            if not self.allowed:
                raise RuntimeError('retained native resource')
            # Ordinary context cleanup may return None on success.
    first, second, exits = Owner(True), Owner(False), []
    @contextmanager
    def context():
        try:
            yield 'admitted'
        finally:
            exits.append(True)
            raise EngineInstallError('writer_cleanup', retained_owners=(first, second, first))
    lease = AdmissionLease(context())
    with pytest.raises(EngineInstallError):
        lease.close()
    with pytest.raises(PapError):
        lease.close()
    assert (first.calls, second.calls) == (1, 1) and not lease.closed
    with pytest.raises(PapError):
        lease.close()
    assert (first.calls, second.calls) == (1, 2) and not lease.closed
    second.allowed = True
    assert lease.close() and lease.closed
    assert (first.calls, second.calls) == (1, 3) and exits == [True]


def test_admission_ownerless_exit_failure_never_reports_closed():
    exits = []
    @contextmanager
    def context():
        try:
            yield 'admitted'
        finally:
            exits.append(True)
            raise RuntimeError('no retained cleanup resource')
    lease = AdmissionLease(context())
    with pytest.raises(RuntimeError):
        lease.close()
    for _ in range(2):
        with pytest.raises(PapError) as pending:
            lease.close()
        assert pending.value.code == 'CLEANUP' and pending.value.owners == (lease,)
        assert not lease.closed
    assert exits == [True]


def test_receipt_model_paths_and_executable_must_match_exact_component_roles(tmp_path):
    def component(id, role, name):
        return SimpleNamespace(id=id, role=role, destination=name, size_bytes=1,
                               sha256=hashlib.sha256(b'x').hexdigest())
    components = [component('runtime', 'runtime', 'runtime'), component('diff', 'diffusion', 'models/diff'),
                  component('vae', 'vae', 'models/vae'), component('text', 'text_encoder', 'models/text')]
    files = [SimpleNamespace(path=c.destination, component_id=c.id, size_bytes=c.size_bytes, sha256=c.sha256)
             for c in components[1:]]
    files.append(SimpleNamespace(path='runtime/bin/sd-cli.exe', component_id='runtime'))
    plan = SimpleNamespace(engine='sdcpp', ready=True, digest='a' * 64, variant='vulkan', components=components)
    installation = SimpleNamespace(root=tmp_path, plan_digest=plan.digest, files=files)
    assert sd_files(plan, installation).executable == tmp_path / 'runtime/bin/sd-cli.exe'
    files.append(SimpleNamespace(path='runtime/sd-cli.exe', component_id='runtime'))
    with pytest.raises(PapError):
        sd_files(plan, installation)


def test_replaced_workspace_input_is_preserved(tmp_path):
    workspace = JobWorkspace(tmp_path)
    path = workspace.input_image(png())
    path.write_bytes(png(64))
    with pytest.raises(Exception):
        workspace.close()
    assert path.read_bytes() == png(64)
    path.write_bytes(png())
    assert workspace.close()


def test_cancelled_cleanup_waiter_retains_the_actual_cleanup_thread(tmp_path):
    async def scenario():
        provider, _, _ = make_provider(tmp_path)
        entered, release = threading.Event(), threading.Event()
        class HeldCleanup:
            cancel_event = threading.Event()
            retained_owners = ()
            def close(self):
                entered.set()
                release.wait(3)
                return True
        owner = HeldCleanup()
        provider._owners.append(owner)
        task = asyncio.create_task(provider.release())
        assert await asyncio.to_thread(entered.wait, 1)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert provider.halted and provider._escaped.tasks
        release.set()
        await asyncio.sleep(0.04)
        await provider.release()
        assert not provider.halted and not provider.retained_owners
    run(scenario())


def test_overlapping_generation_is_rejected_and_event_cancel_has_no_late_output(tmp_path):
    async def scenario():
        provider, _, factory = make_provider(tmp_path)
        await provider.prepare()
        factory.delay = 2
        event = threading.Event()
        task = asyncio.create_task(provider.generate(GenerationParams('first', resolution=32),
                                                     cancel_event=event))
        assert await asyncio.to_thread(factory.generation_started.wait, 1)
        with pytest.raises(PapError) as failure:
            await provider.generate(GenerationParams('second', resolution=32))
        assert failure.value.code == 'BUSY'
        event.set()
        with pytest.raises(PapError) as failure:
            await task
        assert failure.value.code == 'CANCELLED'
        await provider.release()
        assert all(process.closed for process in factory.processes)
    run(scenario())


def test_generation_deadline_retains_actual_work_until_stop_proof(tmp_path):
    async def scenario():
        provider, _, factory = make_provider(tmp_path, config={'job_timeout_s': 0.06})
        await provider.prepare()
        factory.delay = 2
        with pytest.raises(PapError) as failure:
            await provider.generate(GenerationParams('deadline', resolution=32))
        assert failure.value.code == 'TIMEOUT'
        await provider.release()
        assert not provider.retained_owners and all(process.closed for process in factory.processes)
    run(scenario())


def test_cancel_after_partial_output_write_removes_only_reserved_identity(tmp_path):
    async def scenario():
        provider, _, factory = make_provider(tmp_path)
        await provider.prepare()
        factory.delay, factory.partial_before_cancel = 2, True
        task = asyncio.create_task(provider.generate(GenerationParams('partial', resolution=32)))
        assert await asyncio.to_thread(factory.generation_started.wait, 1)
        output = Path(factory.processes[-1].command.arguments[-1])
        assert output.read_bytes() == b'owned incomplete PNG'
        await provider.cancel()
        with pytest.raises(PapError) as failure:
            await task
        assert failure.value.code == 'CANCELLED'
        await provider.release()
        assert not output.exists() and not provider.halted and not provider.retained_owners
    run(scenario())


def test_unconfirmed_child_cannot_release_workspace_or_admission_via_owner_traversal(tmp_path):
    async def scenario():
        provider, admission, factory = make_provider(tmp_path, reference_reader=lambda *_: png())
        await provider.prepare()
        factory.cleanup_allowed = False
        with pytest.raises(PapError):
            await provider.generate(GenerationParams('held child', reference_image=tmp_path / 'ref.png',
                                                     resolution=32))
        command = factory.processes[-1].command
        output = Path(command.arguments[-1])
        reference = Path(command.arguments[command.arguments.index('-r') + 1])
        with pytest.raises(PapError) as failure:
            await provider.release()
        assert failure.value.code == 'CLEANUP'
        assert output.read_bytes() == png() and reference.read_bytes() == png()
        assert not admission.leases[-1].closed
        factory.cleanup_allowed = True
        await provider.release()
        assert not output.exists() and not reference.exists() and admission.leases[-1].closed
    run(scenario())


def test_reserved_output_substitution_and_replaced_job_directory_are_preserved(tmp_path):
    workspace = JobWorkspace(tmp_path)
    path = workspace.reserve_output()
    replacement = workspace.path / 'replacement.png'
    replacement.write_bytes(png())
    workspace._pins.close()  # Simulate substitution only after the original pin is released.
    path.unlink()
    replacement.rename(path)
    from amika.memory.store import _tree
    workspace._pins.enter_context(_tree(workspace.path))
    with pytest.raises(PapError):
        workspace.output_image(32)
    with pytest.raises(Exception):
        workspace.close()
    assert path.read_bytes() == png()
    path.unlink()  # Exact fixture-owned repair; production refuses substituted bytes.
    assert workspace.close()
    directory = JobWorkspace(tmp_path)
    original = directory.path
    directory._pins.close()
    retained = original.with_name(original.name + '-original')
    original.rename(retained)
    original.mkdir()
    assert directory.close() is False and original.exists() and retained.exists()
    original.rmdir()
    retained.rename(original)
    assert directory.close()


def test_oversized_reserved_output_is_rejected_then_cleaned_without_model_sized_read(tmp_path):
    workspace = JobWorkspace(tmp_path)
    path = workspace.reserve_output()
    with path.open('r+b') as stream:
        stream.truncate(32 * 1024 * 1024 + 1)
    with pytest.raises(Exception):
        workspace.output_image(32)
    assert workspace.close() and not path.exists()


@pytest.mark.skipif(os.name != 'nt', reason='Windows delete handle ownership')
def test_empty_directory_delete_handle_survives_failed_close_for_exact_retry(tmp_path, monkeypatch):
    from amika.pap.providers import managed
    workspace = JobWorkspace(tmp_path)
    native = managed._api()
    class FailedFirstClose:
        failed = False
        def __getattr__(self, name):
            return getattr(native, name)
        def CloseHandle(self, handle):
            if not self.failed:
                self.failed = True
                return False
            return native.CloseHandle(handle)
    fixture = FailedFirstClose()
    monkeypatch.setattr(managed, '_api', lambda: fixture)
    with pytest.raises(PapError) as failure:
        workspace.close()
    assert failure.value.code == 'CLEANUP'
    assert len(workspace._delete_handles) == 1 and not workspace.closed
    assert workspace.close() and not workspace._delete_handles


def installed_catalog(root):
    """Install only tiny synthetic bytes via the real planner/download/store boundary."""
    from amika.setup.engine_download import EngineDownloader
    from amika.setup.engine_hardware import EngineHardware
    from amika.setup.engine_install import EngineInstaller
    from amika.setup.engine_manifest import EngineComponent, make_manifest
    from amika.setup.engine_plan import LicenseAcceptance, build_engine_plan
    from amika.setup.engine_store import EngineInstallStore
    components, payloads = [], {}
    for role, destination, name in (
        ('runtime', 'runtime/sdcpp/vulkan', 'sd-cli.exe'),
        ('diffusion', 'models/diffusion.gguf', 'diffusion.gguf'),
        ('vae', 'models/vae.bin', 'vae.bin'),
        ('text_encoder', 'models/text.gguf', 'text.gguf'),
        ('vision_projector', 'models/vision.gguf', 'vision.gguf'),
    ):
        data = (role + ': synthetic bytes never executed or loaded').encode()
        url = 'https://fixture.invalid/' + name
        components.append(EngineComponent(role, 'Synthetic ' + role, url, hashlib.sha256(data).hexdigest(),
                          len(data), 'MIT', 'https://fixture.invalid/LICENSE', role, destination,
                          True, ('sdcpp',), role, variant='vulkan' if role == 'runtime' else '', version='1.0'))
        payloads[url] = data
    manifest = make_manifest(components)
    plan = build_engine_plan(manifest, 'sdcpp', EngineHardware(free_bytes=10**12, gpu_vendor='any'),
                             variant='vulkan')
    class Transport:
        @contextmanager
        def stream(self, method, url, *, headers):
            data = payloads[url]
            yield SimpleNamespace(status_code=200, headers={'content-length': str(len(data))},
                                  iter_raw=lambda chunk_size: iter((data,)))
    store = EngineInstallStore(root)
    installer = EngineInstaller(store, EngineDownloader(store, Transport()), disk_probe=lambda _: 10**12)
    installer.install(plan, LicenseAcceptance(plan.digest, tuple(license.key for license in plan.licenses), True),
                      download_consent=True)
    return store, plan, manifest


def test_real_receipt_admission_drives_native_fixture_without_optional_downloads(tmp_path):
    store, plan, manifest = installed_catalog(tmp_path)
    async def scenario():
        factory = ProcessFactory()
        provider = SdCppProvider({'managed_prepare_timeout_s': 1, 'job_timeout_s': 1}, data_root=tmp_path,
                                 manifest_loader=lambda: manifest, process_start=factory)
        assert await provider.prepare() is provider
        result = await provider.generate(GenerationParams('receipt integration', resolution=32))
        assert result.data == png()
        binary = factory.processes[-1].command.executable
        assert binary.is_relative_to(store.plan_path(plan))
        assert binary.read_bytes().startswith(b'runtime: synthetic')
        await provider.release()
    run(scenario())


def test_real_admission_pins_models_and_blocks_installer_until_child_exit(tmp_path):
    store, plan, manifest = installed_catalog(tmp_path)
    async def scenario():
        factory = ProcessFactory()
        provider = SdCppProvider({'managed_prepare_timeout_s': 1, 'job_timeout_s': 1}, data_root=tmp_path,
                                 manifest_loader=lambda: manifest, process_start=factory)
        await provider.prepare()
        factory.delay = 0.12
        task = asyncio.create_task(provider.generate(GenerationParams('pin proof', resolution=32)))
        assert await asyncio.to_thread(factory.generation_started.wait, 1)
        generation = factory.processes[-1].command
        model = Path(generation.arguments[generation.arguments.index('--diffusion-model') + 1])
        with pytest.raises(OSError):
            model.write_bytes(b'not allowed while pinned')
        with pytest.raises(Exception):
            await asyncio.to_thread(store.inspect, plan)
        assert (await task).data == png()
        assert await asyncio.to_thread(store.inspect, plan) is not None
        await provider.release()
    run(scenario())


def test_real_modified_model_or_current_catalog_cannot_start_an_engine(tmp_path):
    store, plan, manifest = installed_catalog(tmp_path)
    installation = store.inspect(plan)
    (installation.root / 'models/diffusion.gguf').write_bytes(b'tampered')
    async def scenario():
        factory = ProcessFactory()
        provider = SdCppProvider({'managed_prepare_timeout_s': 1}, data_root=tmp_path,
                                 manifest_loader=lambda: manifest, process_start=factory)
        with pytest.raises(PapError) as failure:
            await provider.prepare()
        assert failure.value.code == 'UNAVAILABLE' and not factory.processes
        await provider.release()
    run(scenario())
