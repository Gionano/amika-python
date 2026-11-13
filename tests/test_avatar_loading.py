"""Preparation/ownership fixtures with synthetic assets and file workers, without a GPU."""

from dataclasses import replace
import json
import os
from pathlib import Path
from threading import Event, get_ident
import time
from types import SimpleNamespace

import pytest

from amika.avatar import file_worker, loading, recovery
from amika.avatar.file_worker import AvatarFileTask, receive_frame
from amika.avatar.model import ModelDescriptor
from amika.avatar.snapshot import SnapshotLease, snapshot_placeholder


PARAMETERS = ("ParamAngleX", "ParamBodyAngleY")


@pytest.fixture
def descriptor(tmp_path):
    return ModelDescriptor(tmp_path / "Witch.model3.json",
        (tmp_path / "avatar.moc3", tmp_path / "texture.png"), (), (), (), (),
        model_json=json.dumps({"Version": 3, "FileReferences": {
            "Moc": "avatar.moc3", "Textures": ["texture.png"]}}))


class Lease(SnapshotLease):
    def __init__(self, descriptor, cache_root):
        super().__init__(descriptor)
        self.closed = 0
        cache_root.mkdir(parents=True, exist_ok=True)
        self.generated = cache_root / "generated.model3.json"
        self.generated.write_text(descriptor.model_json, encoding="utf-8")

    def close(self, timeout=3.0):
        self.closed += 1
        self.generated.unlink(missing_ok=True)
        if self._directory is not None:
            if self.journal_required:
                return recovery.cleanup_owned_snapshot(self, recovery.process_identity())
            else:
                self._directory.rmdir()
                self._directory = None
        return True


class Check:
    def __init__(self, descriptor, *, timeout, parameters=PARAMETERS, gate=None,
                 close_allowed=True):
        self.descriptor = descriptor
        self.timeout = timeout
        self.gate = gate
        self.polled = Event()
        self.cancelled = False
        self.close_allowed = close_allowed
        self.close_timeouts = []
        self.stopped = False
        self.result = SimpleNamespace(valid=True, code="ok", parameter_ids=parameters,
                                      parameter_count=len(parameters))

    def poll(self):
        self.polled.set()
        return self.gate is None or self.gate.is_set()

    def cancel(self):
        self.cancelled = True

    def close(self, *, timeout):
        self.close_timeouts.append(timeout)
        if self.close_allowed:
            self.stopped = True
        return self.stopped


def job_fixture(descriptor, tmp_path, **overrides):
    settings = {"validator": lambda selected: descriptor,
                "preparer": lambda snapshot, parameters, cache: Lease(snapshot, cache),
                "preflight_factory": Check}
    settings.update(overrides)
    validator = settings.pop("validator")
    preparer = settings.pop("preparer")
    recovery_report = settings.pop("recovery_report", recovery.RecoveryReport())
    renderer_read = settings.pop("renderer_read_choice", {"backend": "legacy"})
    renderer_prepare = settings.pop("renderer_preparer", lambda choice: choice)
    operations = settings.pop("operations", None)

    def file_task(operation, args, *, timeout):
        # An explicit transport fixture keeps orchestration tests deterministic;
        # the production default always uses an owned filesystem child.
        if operations is not None:
            operations.append(operation)
        value = (recovery_report if operation == "recover" else
                 renderer_read if operation == "renderer_read" else
                 renderer_prepare(args[0]) if operation == "renderer_prepare" else
                 validator(args[0]) if operation == "validate" else preparer(*args[:3]))
        if operation == "snapshot" and isinstance(value, Lease):
            directory = args[3]
            expected = snapshot_placeholder(args[0], args[2], directory)
            expected.journal_required = True
            owner = recovery.process_identity()
            recovery.register_snapshot_owner(expected, owner)
            directory.mkdir()
            assert recovery.claim_snapshot_directory(expected, owner)
            target = directory / "snapshot.model3.json"
            with target.open("xb") as output:
                recovery.claim_snapshot_file(expected, target.name, output, owner)
                output.write(value.generated.read_bytes())
            value.generated.unlink()
            value.generated = target
            changed = value.descriptor != args[0]
            metadata = json.loads(expected.descriptor.model_json)
            if changed:
                metadata["prepared"] = True
            value.descriptor = replace(expected.descriptor, model_json=json.dumps(metadata))
            value.known_files = expected.known_files
            value.manifest_json = "{}"  # Explicit transport fixture; not a native-ready real lease.
            value.journal_required = True
            value.body_parameters = (("ParamBodyAngleY",) if changed else ())
            value._directory, value._cache_root = directory, args[2]
        return SimpleNamespace(
            result=SimpleNamespace(valid=True, code="ok", value=value), stopped=True,
            poll=lambda: True, cancel=lambda: None, close=lambda timeout: True,
        )

    return loading.AvatarLoadJob(descriptor.path, tmp_path / "cache",
                                file_task_factory=file_task, **settings)


def finished(job):
    job.thread.join(timeout=2.0)
    assert job.finished
    assert job.result is not None
    return job.result


def test_validation_and_physics_preparation_run_outside_the_calling_thread(descriptor, tmp_path):
    caller = get_ident()
    threads = []

    def validate(selected):
        assert selected == descriptor.path
        threads.append(get_ident())
        return descriptor

    def prepare(snapshot, parameters, cache):
        assert snapshot is descriptor and parameters == PARAMETERS
        assert cache == tmp_path / "cache"
        threads.append(get_ident())
        return Lease(snapshot, cache)

    job = job_fixture(descriptor, tmp_path, validator=validate, preparer=prepare)
    try:
        assert finished(job).ready
        assert len(threads) == 2 and all(thread != caller for thread in threads)
        assert len(set(threads)) == 1
    finally:
        assert job.close()


def test_recovery_precedes_validation_and_retains_its_exact_report(descriptor, tmp_path):
    report = recovery.RecoveryReport(scanned=4, recovered=1, live=1, preserved=3,
                                     removed_files=2)
    operations = []
    job = job_fixture(descriptor, tmp_path, recovery_report=report, operations=operations)
    try:
        assert finished(job).ready
        assert operations == ["recover", "validate", "snapshot"]
        assert job.recovery_report == report and job._lease.journal_required
    finally:
        assert job.close()


def test_invalid_recovery_report_cannot_start_validation_or_publish_a_lease(descriptor, tmp_path):
    operations = []
    job = job_fixture(descriptor, tmp_path, recovery_report={"recovered": 1},
                      operations=operations)
    try:
        assert finished(job) == loading.AvatarLoadResult(False, "worker_protocol")
        assert operations == ["recover"] and job.take() is None
    finally:
        assert job.close()


def test_recovery_failure_stops_loading_before_validation_and_retains_failure_report(
        descriptor, tmp_path):
    report = recovery.RecoveryReport(scanned=1, failed=1)
    operations = []
    job = job_fixture(descriptor, tmp_path, recovery_report=report, operations=operations)
    try:
        assert finished(job) == loading.AvatarLoadResult(False, "cleanup_failed")
        assert operations == ["recover"] and job.recovery_report == report
        assert job.take() is None and job._lease is None
    finally:
        assert job.close()


def test_changed_metadata_is_preflighted_after_preparation(descriptor, tmp_path):
    derived = replace(descriptor, model_json='{"Version":3,"prepared":true}')
    events = []
    checks = []

    def preflight(snapshot, *, timeout):
        events.append(("preflight", snapshot))
        check = Check(snapshot, timeout=timeout)
        checks.append(check)
        return check

    def prepare(snapshot, parameters, cache):
        assert checks[0].stopped
        assert parameters == PARAMETERS
        events.append(("prepare", snapshot))
        return Lease(derived, cache)

    job = job_fixture(descriptor, tmp_path, preparer=prepare, preflight_factory=preflight)
    try:
        result = finished(job)
        assert result == loading.AvatarLoadResult(True, "ready", 2, 1)
        assert events[:2] == [("preflight", descriptor), ("prepare", descriptor)]
        assert events[2] == ("preflight", job._lease.descriptor)
        assert events[2][1].path.parent == job._lease._directory
        assert all(check.stopped for check in checks)
    finally:
        assert job.close()


def test_snapshot_always_gets_an_independent_final_preflight(descriptor, tmp_path):
    checks = []

    def preflight(snapshot, *, timeout):
        check = Check(snapshot, timeout=timeout)
        checks.append(check)
        return check

    job = job_fixture(descriptor, tmp_path, preflight_factory=preflight)
    try:
        assert finished(job).ready
        assert len(checks) == 2 and checks[0].descriptor is descriptor
        assert checks[1].descriptor.path.parent == job._lease._directory
    finally:
        assert job.close()


def native_renderer_choice(tmp_path):
    return {"backend": "native-core", "core_dll": str(tmp_path / "Core.dll"),
        "core_sha256": "a" * 64, "shader_dir": str(tmp_path / "shaders"),
        "bank_directory": None, "bank": None,
        "framing": {"profile": "witch", "show_wings": True, "body_mode": "full"}}


@pytest.mark.parametrize("explicit", [False, True])
def test_native_renderer_read_or_override_uses_core_for_both_preflights(
        descriptor, tmp_path, monkeypatch, explicit):
    from amika.avatar import core_preflight
    choice, calls, operations = native_renderer_choice(tmp_path), [], []

    def core_check(snapshot, *, dll, sha256, timeout):
        calls.append((snapshot, dll, sha256))
        return Check(snapshot, timeout=timeout)

    monkeypatch.setattr(core_preflight, "CoreModelPreflight", core_check)
    options = {"renderer_settings": tmp_path / "user-data",
        "renderer_read_choice": choice, "operations": operations,
        "preflight_factory": lambda *a, **k: pytest.fail("legacy preflight started")}
    if explicit:
        options["renderer_selection"] = choice
    job = job_fixture(descriptor, tmp_path, **options)
    try:
        assert finished(job).ready and job.renderer_selection == choice
        assert operations == (["recover"] + ([] if explicit else ["renderer_read"])
                              + ["renderer_prepare", "validate", "snapshot"])
        assert len(calls) == 2 and calls[0][0] == descriptor
        assert calls[1][0] == job._lease.descriptor
        assert all(dll == Path(choice["core_dll"]) and digest == choice["core_sha256"]
                   for _, dll, digest in calls)
    finally:
        assert job.close()


def test_native_preflight_catalogue_change_remains_fenced(descriptor, tmp_path, monkeypatch):
    from amika.avatar import core_preflight

    def check(snapshot, *, dll, sha256, timeout):
        return Check(snapshot, timeout=timeout, parameters=PARAMETERS if snapshot == descriptor
                     else ("changed",))

    monkeypatch.setattr(core_preflight, "CoreModelPreflight", check)
    job = job_fixture(descriptor, tmp_path, renderer_selection=native_renderer_choice(tmp_path))
    try:
        assert finished(job).code == "parameter_catalogue_changed"
        assert not job.result.ready and job.take() is None
    finally:
        assert job.close()


def test_renderer_preparation_cannot_change_the_selected_backend(descriptor, tmp_path):
    operations = []
    job = job_fixture(descriptor, tmp_path, renderer_selection=native_renderer_choice(tmp_path),
        renderer_preparer=lambda choice: {"backend": "legacy"}, operations=operations)
    try:
        assert finished(job).code == "worker_protocol" and job.take() is None
        assert operations == ["recover", "renderer_prepare"]
    finally:
        assert job.close()


def test_renderer_choice_is_frozen_before_the_controller_uses_it(descriptor, tmp_path):
    choice = native_renderer_choice(tmp_path)
    seen, entered, release = [], Event(), Event()

    def prepare(value):
        entered.set()
        assert release.wait(1)
        seen.append(value["framing"].copy())
        raise ValueError("fixture stops before native work")

    job = job_fixture(descriptor, tmp_path, renderer_selection=choice, renderer_preparer=prepare)
    try:
        assert entered.wait(1)
        choice["framing"]["body_mode"] = "half"
        release.set()
        assert finished(job).code == "invalid_model"
        assert seen == [{"profile": "witch", "show_wings": True, "body_mode": "full"}]
    finally:
        release.set()
        assert job.close()


@pytest.mark.parametrize("final_parameters", [("ParamAngleX",), ("ParamAngleX", "different")])
def test_changed_final_catalogue_cannot_publish_or_transfer_a_lease(
        descriptor, tmp_path, final_parameters):
    derived = replace(descriptor, model_json='{"Version":3,"prepared":true}')
    lease = Lease(derived, tmp_path / "cache")

    def preflight(snapshot, *, timeout):
        parameters = PARAMETERS if snapshot is descriptor else final_parameters
        return Check(snapshot, timeout=timeout, parameters=parameters)

    job = job_fixture(descriptor, tmp_path, preparer=lambda *_: lease,
                      preflight_factory=preflight)
    try:
        assert finished(job) == loading.AvatarLoadResult(False, "parameter_catalogue_changed")
        assert job.take() is None
        assert lease.generated.exists() and lease.closed == 0
        assert job.close()
        assert not lease.generated.exists() and lease.closed == 1
    finally:
        assert job.close()


def test_cancel_during_validation_prevents_native_preflight_and_preparation(descriptor, tmp_path):
    entered, release = Event(), Event()
    later_stages = []

    def validate(selected):
        entered.set()
        if not release.wait(2.0):
            raise RuntimeError("Fixture gate did not release")
        return descriptor

    def forbidden(*args, **kwargs):
        later_stages.append((args, kwargs))
        raise RuntimeError("Cancelled validation started a later preparation stage")

    job = job_fixture(descriptor, tmp_path, validator=validate, preparer=forbidden,
                      preflight_factory=forbidden)
    try:
        assert entered.wait(1.0)
        job.cancel()
        assert job.take() is None
        release.set()
        assert finished(job) == loading.AvatarLoadResult(False, "cancelled")
        assert job.stopped
        assert not later_stages
    finally:
        release.set()
        assert job.close()


def test_cancel_during_preflight_cancels_and_stops_the_owned_check(descriptor, tmp_path):
    check = Check(descriptor, timeout=1.0, gate=Event())
    preparations = []

    def forbidden(*args):
        preparations.append(args)
        raise RuntimeError("Cancelled preflight started physics preparation")

    job = job_fixture(descriptor, tmp_path, preparer=forbidden,
                      preflight_factory=lambda *args, **kwargs: check)
    try:
        assert check.polled.wait(1.0)
        job.cancel()
        assert finished(job) == loading.AvatarLoadResult(False, "cancelled")
        assert check.cancelled and check.stopped and job.stopped
        assert job.take() is None
        assert not preparations
    finally:
        check.gate.set()
        assert job.close()


def test_cancel_during_preparation_keeps_the_late_lease_owned_for_cleanup(descriptor, tmp_path):
    entered, release = Event(), Event()
    leases = []

    def prepare(snapshot, parameters, cache):
        entered.set()
        if not release.wait(2.0):
            raise RuntimeError("Fixture gate did not release")
        lease = Lease(snapshot, cache)
        leases.append(lease)
        return lease

    job = job_fixture(descriptor, tmp_path, preparer=prepare)
    try:
        assert entered.wait(1.0)
        job.cancel()
        release.set()
        assert finished(job) == loading.AvatarLoadResult(False, "cancelled")
        assert job.take() is None
        assert leases[0].generated.exists() and leases[0].closed == 0
        assert job.close()
        # Cancellation can win before decoding the child lease. The reserved
        # directory, rather than a late result object, owns filesystem cleanup.
        assert not leases[0].generated.exists() and leases[0].closed == 0
    finally:
        release.set()
        assert job.close()


def test_cancel_after_readiness_masks_success_and_prevents_lease_transfer(descriptor, tmp_path):
    lease = Lease(descriptor, tmp_path / "cache")
    job = job_fixture(descriptor, tmp_path, preparer=lambda *_: lease)
    try:
        assert finished(job).ready
        job.cancel()
        assert job.result == loading.AvatarLoadResult(False, "cancelled")
        assert job.take() is None
        assert lease.generated.exists()
        assert job.close()
        assert lease.closed == 1 and not lease.generated.exists()
    finally:
        assert job.close()


def test_prepared_lease_transfers_once_and_job_close_does_not_close_the_new_owner(
        descriptor, tmp_path):
    lease = Lease(descriptor, tmp_path / "cache")
    job = job_fixture(descriptor, tmp_path, preparer=lambda *_: lease)
    try:
        assert finished(job).ready
        assert job.take() is lease
        assert job.take() is None
        assert job.close()
        assert lease.closed == 0 and lease.generated.exists()
    finally:
        assert job.close()
        lease.close()


def test_failed_child_cleanup_retains_generated_files_until_the_child_stops(descriptor, tmp_path):
    derived = replace(descriptor, model_json='{"Version":3,"prepared":true}')
    lease = Lease(derived, tmp_path / "cache")
    final = Check(derived, timeout=1.0, close_allowed=False)

    def preflight(snapshot, *, timeout):
        return Check(snapshot, timeout=timeout) if snapshot is descriptor else final

    job = job_fixture(descriptor, tmp_path, preparer=lambda *_: lease,
                      preflight_factory=preflight)
    try:
        assert finished(job) == loading.AvatarLoadResult(False, "cleanup_failed")
        assert not job.stopped and job.take() is None
        assert not job.close(timeout=0.01)
        assert not final.stopped and lease.generated.exists() and lease.closed == 0
        final.close_allowed = True
        assert job.close(timeout=0.1)
        assert job.stopped and lease.closed == 1 and not lease.generated.exists()
    finally:
        final.close_allowed = True
        assert job.close()


class RetryingJob(loading.AvatarLoadJob):
    """Record deadline forwarding without creating a real preparation thread."""

    def __init__(self, gate=None):
        self.gate = gate
        self.entered = Event()
        self.timeouts = []

    def close(self, timeout=3.0):
        self.timeouts.append(timeout)
        if len(self.timeouts) == 1:
            self.entered.set()
            if self.gate is not None and not self.gate.wait(2.0):
                raise RuntimeError("Fixture gate did not release")
            return False
        return True


@pytest.mark.parametrize("join_elapsed,remaining", [(0.75, 1.25), (2.0, 0.0), (2.5, 0.0)])
def test_deferred_retry_receives_only_the_shutdown_budget_remaining_after_join(
        monkeypatch, join_elapsed, remaining):
    resource = RetryingJob()
    cleanup = loading.DeferredCleanup(resource)
    cleanup.thread.join(timeout=1.0)
    assert not cleanup.thread.is_alive() and cleanup.outcome is False
    now = [100.0]
    monkeypatch.setattr(loading, "time", SimpleNamespace(monotonic=lambda: now[0]))

    def join(timeout):
        assert timeout == 2.0
        now[0] += join_elapsed

    monkeypatch.setattr(cleanup.thread, "join", join)
    assert cleanup.close(timeout=2.0)
    assert resource.timeouts == [3.0, remaining]


def test_deferred_cleanup_does_not_retry_while_the_initial_close_is_running():
    release = Event()
    resource = RetryingJob(release)
    cleanup = loading.DeferredCleanup(resource)
    try:
        assert resource.entered.wait(1.0)
        assert not cleanup.close(timeout=0)
        assert resource.timeouts == [3.0]
        release.set()
        cleanup.thread.join(timeout=1.0)
        assert not cleanup.thread.is_alive()
        assert cleanup.close(timeout=0)
        assert resource.timeouts == [3.0, 0.0]
    finally:
        release.set()
        cleanup.thread.join(timeout=2.0)
        assert not cleanup.thread.is_alive()


def _stall_validation(channel, operation):
    request = json.loads(receive_frame(channel))
    Path(request["args"]["path"]).with_suffix(".entered").write_text("entered")
    while True:
        time.sleep(1)


def _partial_preparation(channel, operation):
    _write_claimed_partial(channel, operation)
    while True:
        time.sleep(1)


def _crashed_preparation(channel, operation):
    _write_claimed_partial(channel, operation)
    os._exit(17)


def _write_claimed_partial(channel, operation):
    descriptor, _, root, directory = file_worker._decode_request(receive_frame(channel), operation)
    lease = snapshot_placeholder(descriptor, root, directory)
    lease.journal_required = True
    owner = file_worker._primary_owner()
    recovery.register_snapshot_owner(lease, owner)
    directory.mkdir()
    assert recovery.claim_snapshot_directory(lease, owner)
    target = directory / "snapshot.model3.json"
    with target.open("xb") as output:
        recovery.claim_snapshot_file(lease, target.name, output, owner)
        output.write(b"{}")


def _selected_fixture(tmp_path):
    (tmp_path / "avatar.moc3").write_bytes(b"MOC3 fixture")
    (tmp_path / "texture.png").write_bytes(b"texture fixture")
    path = tmp_path / "Witch.model3.json"
    path.write_text(json.dumps({"Version": 3, "FileReferences": {
        "Moc": "avatar.moc3", "Textures": ["texture.png"]}}))
    return path


def test_managed_preview_requires_receipt_before_cache_or_native_work(tmp_path):
    data = tmp_path / 'data'
    content = data / 'avatar-imports' / ('a' * 32) / 'content'
    content.mkdir(parents=True)
    selected = _selected_fixture(content)
    before = {path.name: path.read_bytes() for path in content.iterdir()}
    native_calls = []

    def native(*args, **kwargs):
        native_calls.append(True)
        raise AssertionError('Incomplete imports must not reach native preflight')

    job = loading.AvatarLoadJob(selected, data / 'cache', renderer_settings=data,
                               preflight_factory=native, timeout=5.0)
    try:
        job.thread.join(3)
        assert job.finished and job.stopped
        assert not job.result.ready and job.result.code == 'invalid_model'
        assert not native_calls and not (data / 'cache').exists()
        assert {path.name: path.read_bytes() for path in content.iterdir()} == before
        assert not (content.parent / 'receipt.json').exists()
    finally:
        assert job.close(timeout=3)


def _wait_until(predicate, timeout=3.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        Event().wait(0.01)
    raise AssertionError("The owned fixture did not reach its expected stage")


def test_real_stalled_validation_times_out_without_stranding_parent_threads(tmp_path):
    selected = _selected_fixture(tmp_path)
    tasks = []

    def factory(operation, args, *, timeout):
        assert operation in ("recover", "validate")
        kwargs = {"worker_target": _stall_validation} if operation == "validate" else {}
        task = AvatarFileTask(operation, args, timeout=timeout, **kwargs)
        tasks.append(task)
        return task

    job = loading.AvatarLoadJob(selected, tmp_path / "cache", timeout=1.5,
                               file_task_factory=factory, preflight_factory=Check)
    try:
        _wait_until(lambda: selected.with_suffix(".entered").exists())
        job.thread.join(timeout=3.0)
        assert job.finished and job.result.code == "timeout" and not job.result.ready
        assert job.stopped and all(task.stopped for task in tasks)
        assert job.take() is None and job.close(timeout=1.0)
    finally:
        assert job.close(timeout=3.0)


@pytest.mark.parametrize("target,code", [
    (_partial_preparation, "cancelled"), (_crashed_preparation, "worker_crash"),
])
def test_killed_or_crashed_preparation_cleans_the_reserved_directory(tmp_path, target, code):
    selected = _selected_fixture(tmp_path)
    tasks, directories = [], []

    def factory(operation, args, *, timeout):
        kwargs = {}
        if operation == "snapshot":
            directories.append(args[3])
            kwargs["worker_target"] = target
        task = AvatarFileTask(operation, args, timeout=timeout, **kwargs)
        tasks.append(task)
        return task

    job = loading.AvatarLoadJob(selected, tmp_path / "cache", timeout=5.0,
                               file_task_factory=factory, preflight_factory=Check)
    try:
        _wait_until(lambda: directories and
                    (directories[0] / "snapshot.model3.json").is_file())
        if code == "cancelled":
            job.cancel()
        job.thread.join(timeout=3.0)
        assert job.finished and job.result.code == code and not job.result.ready
        assert job.take() is None and job.stopped
        assert job._lease._directory == directories[0]
        assert job.close(timeout=3.0)
        assert not directories[0].exists()
        assert not (directories[0].parent / (directories[0].name + ".owner")).exists()
        assert all(task.stopped for task in tasks)
        assert not job.thread.is_alive()
        assert selected.is_file() and (tmp_path / "avatar.moc3").is_file()
    finally:
        assert job.close(timeout=3.0)
