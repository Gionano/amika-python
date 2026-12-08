"""Managed launch uses one owned pipe and synthetic child state in tests."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import json
import os
from pathlib import Path
from threading import Event
from types import SimpleNamespace

import pytest

from amika.setup import engine_bge_launch as bge
from amika.setup import engine_bootstrap, engine_environment
from amika.setup.engine_probe import _data_environment_fixture, _with_bundled_bge_service
from amika.setup.engine_process import CommandResult, EngineProcessError, ProcessCommand
from test_engine_environment import cleanup_stage


REVISION = "a" * 40
TOKEN = "b" * 64


@pytest.fixture
def command(tmp_path):
    executable = tmp_path / "python.exe"
    executable.write_bytes(b"inert interpreter")
    model = tmp_path / "model"
    return ProcessCommand(executable, ("-I", "-S", "-B", str(tmp_path / "service.py"),
        "--model-dir", str(model), "--manifest", str(tmp_path / "model.json"),
        "--manifest-sha256", "c" * 64, "--revision", REVISION,
        "--cache-dir", str(tmp_path / "cache"), "--device", "cpu"), tmp_path, {})


class Lease:
    def __init__(self, *, releasable=True):
        self.closes = 0
        self.releasable = releasable

    def close(self):
        self.closes += 1
        return self.releasable


class Child:
    def __init__(self, tails=(), *, running=True, allow_stop=True, keep_after_poll=True):
        self._tails = iter(tails)
        self._stdout = b""
        self.running = running
        self.cleanup_pending = True
        self.allow_stop = allow_stop
        self.keep_after_poll = keep_after_poll
        self.stop_calls = 0

    @property
    def log_tail(self):
        self._stdout = next(self._tails, self._stdout)
        self.running = self.keep_after_poll
        return self._stdout, b"private stderr content"

    def stop(self, timeout_seconds=5.0):
        self.stop_calls += 1
        if not self.allow_stop:
            return False
        self.running = False
        if self.cleanup_pending:
            self.cleanup_pending = not self.owners.close()
        return not self.cleanup_pending


def line(**fields):
    event = dict(kind="amika_bge_ready", token=TOKEN, revision=REVISION, device="cpu", port=32123)
    event.update(fields)
    return json.dumps(event).encode("ascii") + b"\r\n"


def start_hook(monkeypatch, child, *, error=None):
    monkeypatch.setattr(bge.secrets, "token_hex", lambda _: TOKEN)

    def start(actual, **kwargs):
        assert actual.arguments[-6:] == ("--host", "127.0.0.1", "--port", "0", "--startup-token", TOKEN)
        assert kwargs["max_output_bytes"] is None
        child.owners, = kwargs["retained_resources"]
        if error is not None:
            raise EngineProcessError(error, child)
        return child

    monkeypatch.setattr(bge, "start_owned_process", start)


def test_owned_ready_pipe_requires_a_complete_line_and_retains_leases(command, monkeypatch):
    ready = b"inert runtime log\n" + line()
    child = Child((ready[:-1], ready))
    start_hook(monkeypatch, child)
    leases = (Lease(), Lease(), Lease())
    service = bge.start_managed_bge(command, revision=REVISION, device="cpu", retained_resources=leases)
    assert (service.base_url, service.revision, service.device) == ("http://127.0.0.1:32123", REVISION, "cpu")
    assert service.running and service.cleanup_pending and not any(lease.closes for lease in leases)
    assert service.close() and not service.running and not service.cleanup_pending
    assert service.close() and all(lease.closes == 1 for lease in leases)
    assert TOKEN not in repr(service)


@pytest.mark.parametrize("stdout", [line(token="1" * 64), line(revision="e" * 40), line(device="cuda"),
    line(port=True), line(port="32123"), line(port=0), line(port=65536), line(unexpected="x"),
    line() + line(), line().replace(b'"port":', b'"port": 1, "port":'),
    line()[:-3] + b",broken}\n"])
def test_malformed_ready_record_stops_exact_child_and_suppresses_contents(command, monkeypatch, stdout):
    child = Child((stdout,))
    start_hook(monkeypatch, child)
    lease = Lease()
    with pytest.raises(bge.BgeLaunchError, match="^readiness_mismatch$") as caught:
        bge.start_managed_bge(command, revision=REVISION, device="cpu", retained_resources=(lease,))
    assert not caught.value.retained_owners and child.stop_calls == lease.closes == 1


@pytest.mark.parametrize("initial,after_poll", [(False, True), (True, False)])
def test_root_exit_retires_owned_job_even_with_ready_output(command, monkeypatch, initial, after_poll):
    child = Child((line(),), running=initial, keep_after_poll=after_poll)
    start_hook(monkeypatch, child)
    lease = Lease()
    with pytest.raises(bge.BgeLaunchError, match="^process_exit$"):
        bge.start_managed_bge(command, revision=REVISION, device="cpu", retained_resources=(lease,))
    assert child.stop_calls == lease.closes == 1


@pytest.mark.parametrize("cause", ["cancelled", "deadline"])
def test_interruption_stops_child_and_preserves_exact_leases_on_failed_cleanup(command, monkeypatch, cause):
    child = Child((b"loader still running\n",), allow_stop=False)
    start_hook(monkeypatch, child)
    lease, cancel = Lease(), Event()

    def wait(_delay):
        if cause == "cancelled":
            cancel.set()
        else:
            clock[0] += 5

    clock = [0.0]
    monkeypatch.setattr(bge, "time", SimpleNamespace(monotonic=lambda: clock[0], sleep=wait))
    with pytest.raises(bge.BgeLaunchError, match="^cleanup_pending$") as caught:
        bge.start_managed_bge(command, revision=REVISION, device="cpu", retained_resources=(lease,),
                              cancel=cancel, timeout_seconds=1)
    assert caught.value.retained_owners == (child,)
    assert child.running and child.cleanup_pending and lease.closes == 0
    child.allow_stop = True
    assert child.stop() and lease.closes == 1


def test_spawn_failure_owns_transferred_leases_until_confirmed_stop(command, monkeypatch):
    child = Child(allow_stop=False)
    start_hook(monkeypatch, child, error="job_assign")
    lease = Lease()
    with pytest.raises(bge.BgeLaunchError, match="^cleanup_pending$") as caught:
        bge.start_managed_bge(command, revision=REVISION, device="cpu", retained_resources=(lease,))
    assert caught.value.retained_owners == (child,) and lease.closes == 0
    child.allow_stop = True
    assert child.stop() and lease.closes == 1


def test_cancellation_during_ready_read_wins_over_the_complete_frame(command, monkeypatch):
    cancelled = Event()

    class CancellingChild(Child):
        @property
        def log_tail(self):
            cancelled.set()
            return super().log_tail

    child, lease = CancellingChild((line(),)), Lease()
    start_hook(monkeypatch, child)
    with pytest.raises(bge.BgeLaunchError, match="^cancelled$"):
        bge.start_managed_bge(command, revision=REVISION, device="cpu", retained_resources=(lease,),
                              cancel=cancelled)
    assert child.stop_calls == lease.closes == 1


@pytest.mark.parametrize("failure", ["missing_flag", "relative_path", "external_host", "wrong_device", "precancel"])
def test_invalid_or_pre_cancelled_command_never_starts_and_retires_leases(command, monkeypatch, failure):
    monkeypatch.setattr(bge, "start_owned_process", lambda *a, **k: pytest.fail("unexpected child start"))
    revision, device, cancel = REVISION, "cpu", Event()
    if failure == "precancel":
        cancel.set()
    elif failure == "wrong_device":
        device = "cuda"
    else:
        args = command.arguments
        if failure == "missing_flag":
            args = args[:-2]
        elif failure == "relative_path":
            args = (*args[:5], "relative model", *args[6:])
        else:
            args = (*args[:-2], "--host", "0.0.0.0")
        command = replace(command, arguments=args)
    lease = Lease()
    expected = "cancelled" if failure == "precancel" else "invalid_command"
    with pytest.raises(bge.BgeLaunchError, match=f"^{expected}$"):
        bge.start_managed_bge(command, revision=revision, device=device, retained_resources=(lease,), cancel=cancel)
    assert lease.closes == 1


def test_prelaunch_cleanup_failure_preserves_exact_lease_for_explicit_retry(command, monkeypatch):
    monkeypatch.setattr(bge, "start_owned_process", lambda *a, **k: pytest.fail("unexpected child start"))
    lease = Lease(releasable=False)
    with pytest.raises(bge.BgeLaunchError, match="^cleanup_pending$") as caught:
        bge.start_managed_bge(command, revision=REVISION, device="cpu", retained_resources=(lease,),
                              timeout_seconds=True)
    owner, = caught.value.retained_owners
    assert owner.resources == [lease] and lease.closes == 1
    lease.releasable = True
    assert owner.retry_cleanup() and lease.closes == 2


def _off_gui(fn, *args, **kwargs):
    with ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(fn, *args, **kwargs).result()


@pytest.fixture
def verified_candidate(tmp_path, monkeypatch, request):
    if os.name != "nt":
        pytest.skip("Windows native environment and model pins")
    contract, components, inputs, _ = _data_environment_fixture(tmp_path)
    contract, components = _off_gui(_with_bundled_bge_service, contract, components)
    if getattr(request, "param", False):
        script = replace(contract.service.script, sha256="0" * 64)
        contract = replace(contract, service=replace(contract.service, script=script))
        components = tuple(replace(item, sha256=script.sha256) if item.id == script.component_id
                           else item for item in components)
    recipe = engine_environment.derive_environment_recipe(contract, components, inputs=inputs)
    installation = tmp_path / "installation"
    for entry in contract.model.files:
        target = installation / entry.path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"{}" if target.suffix == ".json" else b"Inert model weights fixture.")
    system = tmp_path / "Windows"
    (system / "System32").mkdir(parents=True)
    materialized = engine_environment.materialize_environment(recipe, inputs, stage=tmp_path / "environment")

    def verify_child(command, *, retained_resources, **kwargs):
        payload = json.loads(Path(command.arguments[5]).read_bytes())
        result = engine_bootstrap._expected_result(payload, command.arguments[7])
        assert retained_resources[0].close()
        return CommandResult(0, engine_bootstrap._canonical(result), b"")

    monkeypatch.setattr(engine_bootstrap, "run_owned_command", verify_child)
    try:
        receipt = _off_gui(engine_bootstrap.verify_environment, contract, components, inputs,
            environment_root=materialized.root, work_root=tmp_path / "verification", system_root=system)
        yield SimpleNamespace(recipe=recipe, inputs=inputs, receipt=receipt,
            copy_receipt=materialized.receipt, installation=installation, system=system,
            work=tmp_path / "startup")
    finally:
        assert cleanup_stage(materialized.owner)


def _launch(candidate, **kwargs):
    return _off_gui(bge.launch_verified_bge, candidate.recipe, candidate.inputs, candidate.receipt,
        installation_root=candidate.installation, work_root=candidate.work,
        system_root=candidate.system, **kwargs)


def test_verified_launch_holds_native_inputs_through_owned_readiness(verified_candidate, monkeypatch):
    candidate = verified_candidate
    child = Child((line(),), allow_stop=False)
    monkeypatch.setattr(bge.secrets, "token_hex", lambda _: TOKEN)
    monkeypatch.setattr(bge.os, "cpu_count", lambda: 16)
    held = []

    def start(command, *, retained_resources, on_owner, **kwargs):
        assert command.executable == candidate.receipt.root / "runtime/python.exe"
        assert command.cwd == command.executable.parent
        assert command.arguments[:3] == ("-I", "-S", "-B")
        script = Path(command.arguments[3])
        options = dict(zip(command.arguments[4::2], command.arguments[5::2]))
        assert options["--startup-token"] == TOKEN and options["--port"] == "0"
        assert options["--host"] == "127.0.0.1" and options["--device"] == "cpu"
        assert Path(command.environment["TEMP"]).is_dir() and "AMIKA_FIXTURE_TOKEN" not in command.environment
        assert command.environment["OMP_NUM_THREADS"] == command.environment["MKL_NUM_THREADS"] == "4"
        assert command.environment["OPENBLAS_NUM_THREADS"] == "1"
        assert not Path(options["--cache-dir"]).exists()
        model_file = Path(options["--model-dir"]) / "config.json"
        manifest = Path(options["--manifest"])
        assert json.loads(manifest.read_bytes())["revision"] == options["--revision"] == REVISION
        assert model_file.read_bytes() == b"{}" and b"--startup-token" in script.read_bytes()
        held.extend((command.executable, model_file, manifest, script))
        child.owners, = retained_resources
        on_owner(child)
        return child

    monkeypatch.setenv("AMIKA_FIXTURE_TOKEN", "ambient fixture value")
    monkeypatch.setattr(bge, "start_owned_process", start)
    def release_stage():
        assert not held[-1].exists()
        held[1].write_bytes(b"{}")
        return True

    resource = SimpleNamespace(retry_cleanup=release_stage)
    service = _launch(candidate, retained_resources=(resource,))
    try:
        assert service.running and service.base_url == "http://127.0.0.1:32123"
        assert not service.close() and service.cleanup_pending
        for path in held:
            with pytest.raises(OSError):
                path.write_bytes(b"blocked")
    finally:
        child.allow_stop = True
        assert cleanup_stage(SimpleNamespace(retry_cleanup=lambda: _off_gui(service.close)))
    assert not service.cleanup_pending
    assert len(service.embedding_fingerprint) == 64
    assert (candidate.work / "model-manifest.json").is_file()
    assert not (candidate.work / "bge.py").exists()
    (candidate.installation / "models/bge/config.json").write_bytes(b"{}")

    child = Child((line(port=32124),))
    candidate.work = candidate.work.with_name("another-startup")
    restarted = _launch(candidate)
    try:
        assert restarted.base_url != service.base_url
        assert restarted.embedding_fingerprint == service.embedding_fingerprint
    finally:
        assert cleanup_stage(SimpleNamespace(retry_cleanup=lambda: _off_gui(restarted.close)))


@pytest.mark.parametrize("kind", ["copy", "recreated", "wrong_tree", "cancelled", "overlap", "model"])
def test_invalid_or_cancelled_candidate_never_reaches_process(verified_candidate, monkeypatch, kind):
    candidate, stop = verified_candidate, Event()
    monkeypatch.setattr(bge, "start_owned_process", lambda *a, **k: pytest.fail("unexpected child start"))
    code = "verification_receipt_changed"
    if kind == "copy":
        candidate.receipt = candidate.copy_receipt
    elif kind == "recreated":
        candidate.receipt = replace(candidate.receipt)
    elif kind == "wrong_tree":
        target = candidate.receipt.root / "runtime/python.exe"
        before = target.read_bytes()
        target.write_bytes(b"X" + before[1:])
        code = "ENVIRONMENT_FILE_CHANGED"
    elif kind == "cancelled":
        stop.set()
        code = "cancelled"
    elif kind == "overlap":
        candidate.work = candidate.installation / "nested"
        code = "invalid_work_root"
    else:
        target = candidate.installation / "models/bge/config.json"
        before = target.read_bytes()
        target.write_bytes(b"X" + before[1:])
        code = "BGE_MODEL_ADMISSION"
    try:
        with pytest.raises(RuntimeError, match=f"^{code}$") as failure:
            _launch(candidate, cancel=stop)
        assert not failure.value.retained_owners
        assert not (candidate.work / "bge.py").exists()
        if kind != "model":
            assert not candidate.work.exists()
    finally:
        if kind in ("wrong_tree", "model"):
            target.write_bytes(before)


@pytest.mark.parametrize("verified_candidate", [True], indirect=True)
def test_reviewed_service_hash_must_match_registered_bytes(verified_candidate, monkeypatch):
    candidate = verified_candidate
    monkeypatch.setattr(bge, "start_owned_process", lambda *a, **k: pytest.fail("unexpected child start"))
    with pytest.raises(RuntimeError, match="^resource-changed$") as failure:
        _launch(candidate)
    assert not failure.value.retained_owners
    assert not (candidate.work / "bge.py").exists()
    (candidate.installation / "models/bge/config.json").write_bytes(b"{}")


def test_verified_launch_accepts_cleanup_ownership_even_before_validation():
    lease = Lease(releasable=False)
    with pytest.raises(bge.BgeLaunchError, match="^cleanup_pending$") as failure:
        bge.launch_verified_bge(None, (), None, installation_root=None, work_root=None,
                                system_root=None, timeout_seconds=-1, retained_resources=(lease,))
    owner, = failure.value.retained_owners
    assert owner.resources == [lease]
    lease.releasable = True
    assert owner.retry_cleanup()
