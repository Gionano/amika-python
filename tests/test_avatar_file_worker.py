"""Filesystem process fixtures; no native SDK, models, providers, or devices."""

from copy import deepcopy
from dataclasses import replace
import json
import os
import socket
import struct
from threading import Event, Thread, get_ident
import time
from types import SimpleNamespace

import pytest

from amika.avatar import file_worker
from amika.avatar.model import validate_model
from amika.avatar.physics import PreparedModel


def _stall_without_reading(channel, operation):
    # Spawn receives only this tiny socket/token; the large request stays in
    # timed socket writes rather than Windows' blocking process-start pickle.
    while True:
        time.sleep(1.0)


def _crash_after_creating_owned_directory(channel, operation):
    descriptor, parameters, root, directory = file_worker._decode_request(
        file_worker.receive_frame(channel), operation)
    directory.mkdir(parents=True)
    (directory / "prepared.physics3.json").write_text("interrupted", encoding="utf-8")
    os._exit(17)


def _stall_after_partial_response(channel, operation):
    file_worker.receive_frame(channel)
    channel.sendall(struct.pack("!I", 100) + b"partial")
    while True:
        time.sleep(1.0)


@pytest.fixture
def descriptor(tmp_path):
    root = tmp_path / "selected"
    root.mkdir()
    (root / "avatar.moc3").write_bytes(b"MOC3 fixture")
    (root / "texture.png").write_bytes(b"texture fixture")
    (root / "avatar.physics3.json").write_text(json.dumps({"PhysicsSettings": [{"Output": [
        {"Destination": {"Target": "Parameter", "Id": "ParamBodyAngleX"}, "Weight": 100}]}]}),
        encoding="utf-8")
    selected = root / "Witch.model3.json"
    selected.write_text(json.dumps({"Version": 3, "FileReferences": {"Moc": "avatar.moc3",
        "Textures": ["texture.png"], "Physics": "avatar.physics3.json"}}), encoding="utf-8")
    return validate_model(selected)


def _prepared(descriptor, root, directory):
    target = directory / "prepared.physics3.json"
    metadata = json.loads(descriptor.model_json)
    metadata["FileReferences"]["Physics"] = target.as_posix()
    derived = replace(descriptor, model_json=json.dumps(metadata), physics_path=target,
                      references=tuple(target if path == descriptor.physics_path else path
                                       for path in descriptor.references))
    return PreparedModel(derived, ("ParamBodyAngleX",), directory, root)


def _payload(operation, value):
    return file_worker._encode(file_worker._response_data(
        operation, file_worker.AvatarFileResult(True, "ok", value)))


def _wire(payload):
    return struct.pack("!I", len(payload)) + payload


def test_import_admission_wire_is_exact_and_rejects_nonboolean_success(tmp_path):
    args = (tmp_path, tmp_path / 'avatar-imports' / ('a' * 32) / 'content' / 'avatar.model3.json')
    request = file_worker._encode(file_worker._request_data('import_admit', args))
    assert file_worker._decode_request(request, 'import_admit') == args
    response = _payload('import_admit', True)
    assert file_worker._decode_result(response, 'import_admit', args).value is True
    forged = json.loads(response)
    forged['value'] = 1
    with pytest.raises(file_worker.FileWireError):
        file_worker._decode_result(file_worker._encode(forged), 'import_admit', args)
    malformed = json.loads(request)
    malformed['args']['receipt_path'] = str(tmp_path / 'external.json')
    with pytest.raises(file_worker.FileWireError):
        file_worker._decode_request(file_worker._encode(malformed), 'import_admit')


class Process:
    """Only a socket/thread; a virtual process controls failure/exit ownership."""

    def __init__(self, *, target, args, name, daemon, wire, running=False,
                 stoppable=True, exitcode=0, close_failures=0):
        self.args = args
        self.channel = args[0].dup()
        self.wire = wire
        self.running = running
        self.stoppable = stoppable
        self.exitcode = exitcode
        self.close_failures = close_failures
        self.close_attempts = 0
        self.alive = False
        self.pid = None
        self.closed = self.terminated = self.killed = False
        self.request = None
        self.started = Event()
        self.thread = None
        self.start_thread = None

    def _serve(self):
        try:
            self.request = file_worker.receive_frame(self.channel, deadline=time.monotonic() + 2)
            self.channel.sendall(self.wire)
        except (OSError, file_worker.FileWireError):
            pass
        finally:
            self.channel.close()
            if not self.running:
                self.alive = False

    def start(self):
        self.start_thread = get_ident()
        self.pid = 12345
        self.alive = True
        self.thread = Thread(target=self._serve, daemon=False)
        self.thread.start()
        self.started.set()

    def is_alive(self):
        return self.alive

    def join(self, timeout):
        if self.thread:
            self.thread.join(timeout)

    def terminate(self):
        self.terminated = True
        if self.stoppable:
            self.alive = False
            self.channel.close()

    def kill(self):
        self.killed = True
        if self.stoppable:
            self.alive = False
            self.channel.close()

    def close(self):
        self.close_attempts += 1
        assert not self.alive
        if self.close_failures:
            self.close_failures -= 1
            raise OSError("Fixture handle close failed")
        self.channel.close()
        if self.thread:
            self.thread.join(1.0)
            assert not self.thread.is_alive()
        self.closed = True


def controller(monkeypatch, operation, args, payload=None, wire=None, **settings):
    children = []

    def construct(**kwargs):
        child = Process(**kwargs, wire=wire if wire is not None else _wire(payload), **settings)
        children.append(child)
        return child

    monkeypatch.setattr(file_worker.mp, "get_context", lambda mode: SimpleNamespace(Process=construct))
    return file_worker.AvatarFileTask(operation, args, timeout=2.0), children


def finished(task):
    assert task.wait(3.0)
    assert task.poll() and task.result is not None
    return task.result


def test_spawn_and_request_io_stay_outside_caller_and_spawn_args_stay_tiny(monkeypatch, descriptor):
    caller = get_ident()
    task, children = controller(monkeypatch, "validate", (descriptor.path,),
                                _payload("validate", descriptor))
    try:
        result = finished(task)
        assert result.valid and result.value == descriptor
        child = children[0]
        assert child.start_thread != caller and len(child.args) == 2
        assert isinstance(child.args[0], socket.socket) and child.args[1] == "validate"
        assert file_worker._decode_request(child.request, "validate") == (descriptor.path,)
        assert task.stopped and child.closed and not task.thread.daemon
        assert descriptor.model_json not in repr(result)
        assert task.close() and task.result == result
    finally:
        assert task.close()


def test_success_is_not_published_before_child_exit(monkeypatch, descriptor):
    task, children = controller(monkeypatch, "validate", (descriptor.path,),
                                _payload("validate", descriptor), running=True)
    try:
        for _ in range(1000):
            if children:
                break
            Event().wait(0.001)
        assert children and children[0].started.wait(1)
        children[0].thread.join(1)
        assert not children[0].thread.is_alive()
        assert task.result is None and not task.stopped
        children[0].alive = False
        assert finished(task).valid and task.stopped
    finally:
        if children:
            children[0].alive = False
        assert task.close()


@pytest.mark.parametrize("problem", ["wrong_operation", "unknown_code", "failure_value",
    "false_cleanup", "duplicate_field", "extra_field", "nonfinite", "relative_path"])
def test_strict_response_schema_rejects_untrusted_values(monkeypatch, descriptor, problem):
    operation = "cleanup" if problem == "false_cleanup" else "validate"
    args = (PreparedModel(descriptor),) if operation == "cleanup" else (descriptor.path,)
    data = json.loads(_payload(operation, True if operation == "cleanup" else descriptor))
    if problem == "wrong_operation":
        data["operation"] = "prepare"
    elif problem == "unknown_code":
        data["code"] = "private path diagnostic"
    elif problem == "failure_value":
        data.update(valid=False, code="invalid_model")
    elif problem == "false_cleanup":
        data["value"] = False
    elif problem == "extra_field":
        data["private"] = "asset path"
    elif problem == "nonfinite":
        data["value"]["physics_json"] = '{"Weight":NaN}'
    elif problem == "relative_path":
        data["value"]["references"][0] = "../outside.moc3"
    payload = json.dumps(data).encode()
    if problem == "duplicate_field":
        payload = payload[:-1] + b',"valid":true}'
    task, children = controller(monkeypatch, operation, args, payload)
    try:
        result = finished(task)
        assert not result.valid and result.code == "worker_protocol" and result.value is None
        assert "private" not in repr(result) and task.stopped
    finally:
        assert task.close()


@pytest.mark.parametrize("wire", [b"", b"\x00\x00", struct.pack("!I", 10) + b"short",
                                 struct.pack("!I", file_worker.MAX_FRAME_BYTES + 1)])
def test_empty_partial_or_oversized_frame_never_publishes_value(monkeypatch, descriptor, wire):
    task, children = controller(monkeypatch, "validate", (descriptor.path,), wire=wire)
    try:
        result = finished(task)
        assert not result.valid and result.code == "worker_protocol" and result.value is None
        assert task.stopped
    finally:
        assert task.close()


@pytest.mark.parametrize("change", ["wrong_directory", "no_directory", "changed_metadata",
                                   "changed_references", "changed_catalogue"])
def test_prepared_reply_cannot_discard_or_redirect_known_directory_ownership(
        monkeypatch, descriptor, tmp_path, change):
    root = tmp_path / "cache"
    owned = root / ("amika-physics-" + "a" * 32)
    lease = _prepared(descriptor, root, owned)
    if change == "wrong_directory":
        lease = _prepared(descriptor, root, root / ("amika-physics-" + "b" * 32))
    elif change == "no_directory":
        lease._directory = lease._cache_root = None
        lease.body_parameters = ()
    elif change == "changed_metadata":
        data = json.loads(lease.descriptor.model_json)
        data["FileReferences"]["Moc"] = "unselected.moc3"
        lease.descriptor = replace(lease.descriptor, model_json=json.dumps(data))
    elif change == "changed_references":
        lease.descriptor = replace(lease.descriptor,
                                   references=lease.descriptor.references + (tmp_path / "extra",))
    elif change == "changed_catalogue":
        lease.descriptor = replace(lease.descriptor, lip_parameters=("different",))
    task, children = controller(monkeypatch, "prepare",
        (descriptor, ("ParamBodyAngleX", "ParamAngleX"), root, owned), _payload("prepare", lease))
    try:
        result = finished(task)
        assert not result.valid and result.code == "worker_protocol" and result.value is None
        assert task.stopped
    finally:
        assert task.close()


def test_no_generated_directory_is_allowed_only_for_unchanged_model(monkeypatch, descriptor, tmp_path):
    lease = PreparedModel(descriptor)
    task, children = controller(monkeypatch, "prepare",
        (descriptor, (), tmp_path / "cache", tmp_path / "cache" / ("amika-physics-" + "c" * 32)),
        _payload("prepare", lease))
    try:
        result = finished(task)
        assert result.valid and result.value.descriptor == descriptor
        assert result.value._directory is None and not result.value.body_parameters
    finally:
        assert task.close()


def test_failure_to_close_child_handle_rejects_success_and_retries_owned_handle(monkeypatch, descriptor):
    task, children = controller(monkeypatch, "validate", (descriptor.path,),
                                _payload("validate", descriptor), close_failures=2)
    try:
        result = finished(task)
        child = children[0]
        assert not result.valid and result.code == "cleanup_failed" and result.value is None
        assert not task.stopped and task._process is child
        assert not task.close(timeout=0.01) and child.close_attempts == 2
        assert task.close(timeout=0.01) and child.close_attempts == 3 and task.stopped
        assert not task.result.valid and task.result.code == "cleanup_failed"
    finally:
        assert task.close()


def test_socket_close_failure_rejects_success_and_retains_socket_until_retry(monkeypatch, descriptor):
    socketpair = file_worker.socket.socketpair
    wrappers = []

    class Socket:
        def __init__(self, channel):
            self.channel = channel
            self.close_attempts = 0

        def __getattr__(self, name):
            return getattr(self.channel, name)

        def close(self):
            self.close_attempts += 1
            if self.close_attempts <= 2:
                raise OSError("Fixture socket close failed")
            self.channel.close()

    def pair():
        receiver, sender = socketpair()
        wrapper = Socket(receiver)
        wrappers.append(wrapper)
        return wrapper, sender

    monkeypatch.setattr(file_worker.socket, "socketpair", pair)
    task, children = controller(monkeypatch, "validate", (descriptor.path,),
                                _payload("validate", descriptor))
    try:
        result = finished(task)
        assert not result.valid and result.code == "cleanup_failed" and result.value is None
        assert task._process is None and not task.stopped
        assert not task.close(timeout=0.01)
        assert task._channels == wrappers and wrappers[0].close_attempts == 2
        assert task.close(timeout=0.01) and task.stopped
        assert wrappers[0].close_attempts == 3 and task.result.code == "cleanup_failed"
    finally:
        assert task.close()


@pytest.mark.parametrize("timeout", [0.0, 0.03])
def test_close_returns_within_budget_while_another_cleanup_caller_holds_the_lock(
        monkeypatch, descriptor, timeout):
    task, children = controller(monkeypatch, "validate", (descriptor.path,),
                                _payload("validate", descriptor))
    assert finished(task).valid
    done, outcomes = Event(), []

    def close():
        outcomes.append(task.close(timeout=timeout))
        done.set()

    task._cleanup_lock.acquire()
    caller = Thread(target=close, daemon=False)
    try:
        caller.start()
        assert done.wait(0.5)
        assert outcomes == [False]
    finally:
        task._cleanup_lock.release()
        caller.join(1.0)
        assert not caller.is_alive() and task.close(timeout=0)


def test_unreaped_child_remains_owned_until_cancel_cleanup_retry(monkeypatch, descriptor):
    task, children = controller(monkeypatch, "validate", (descriptor.path,),
                                _payload("validate", descriptor), running=True, stoppable=False)
    try:
        for _ in range(1000):
            if children:
                break
            Event().wait(0.001)
        assert children and children[0].started.wait(1)
        task.cancel()
        result = finished(task)
        child = children[0]
        assert not result.valid and result.code == "cancelled" and result.value is None
        assert not task.stopped and task._process is child
        assert not task.close(timeout=0.01) and child.terminated and child.killed
        child.stoppable = True
        assert task.close(timeout=0.2) and task.stopped and child.closed
    finally:
        if children:
            children[0].stoppable = True
        assert task.close()


def test_cancel_after_completion_masks_value_but_preserves_confirmed_cleanup(monkeypatch, descriptor):
    task, children = controller(monkeypatch, "validate", (descriptor.path,),
                                _payload("validate", descriptor))
    try:
        assert finished(task).valid
        task.cancel()
        assert task.result == file_worker.AvatarFileResult(False, "cancelled")
        assert task.close() and task.stopped
    finally:
        assert task.close()


@pytest.mark.parametrize("mode", ["cancel", "timeout"])
def test_real_stalled_child_does_not_block_large_request_cancel_or_parent_exit(
        descriptor, tmp_path, mode):
    metadata = json.loads(descriptor.model_json)
    metadata["padding"] = "x" * (4 * 1024 * 1024)
    large = replace(descriptor, model_json=json.dumps(metadata))
    root = tmp_path / "cache"
    task = file_worker.AvatarFileTask("prepare",
        (large, ("ParamBodyAngleX", "ParamAngleX"), root, root / ("amika-physics-" + "d" * 32)),
        timeout=1.5, worker_target=_stall_without_reading)
    started = time.monotonic()
    try:
        if mode == "cancel":
            while task._process is None or task._process.pid is None:
                assert time.monotonic() - started < 2.0
                Event().wait(0.005)
            task.cancel()
        assert task.wait(4.0)
        result = task.result
        assert not result.valid and result.code == ("cancelled" if mode == "cancel" else "timeout")
        assert result.value is None and task.stopped and task.close()
        assert time.monotonic() - started < 4.0
    finally:
        assert task.close(timeout=3.0)


def test_real_prepare_crash_preserves_the_exact_known_directory_for_parent_cleanup(descriptor, tmp_path):
    root = tmp_path / "cache"
    owned = root / ("amika-physics-" + "e" * 32)
    task = file_worker.AvatarFileTask("prepare",
        (descriptor, ("ParamBodyAngleX", "ParamAngleX"), root, owned), timeout=3.0,
        worker_target=_crash_after_creating_owned_directory)
    try:
        result = finished(task)
        assert not result.valid and result.code == "worker_crash" and result.value is None and task.stopped
        assert (owned / "prepared.physics3.json").read_text(encoding="utf-8") == "interrupted"
        assert task.close() and owned.exists()
    finally:
        assert task.close()


def test_real_partial_reply_times_out_without_unbounded_recv(descriptor):
    task = file_worker.AvatarFileTask("validate", (descriptor.path,), timeout=1.0,
                                     worker_target=_stall_after_partial_response)
    try:
        assert task.wait(3.0)
        assert task.result == file_worker.AvatarFileResult(False, "timeout")
        assert task.stopped and task.close()
    finally:
        assert task.close(timeout=2.0)


def test_real_validate_prepare_cleanup_roundtrip_uses_json_and_keeps_selected_assets(descriptor, tmp_path):
    before = {path: path.read_bytes() for path in descriptor.references}
    root = tmp_path / "cache"
    owned = root / ("amika-physics-" + "f" * 32)
    validate = file_worker.AvatarFileTask("validate", (descriptor.path,), timeout=5.0)
    prepare = cleanup = None
    try:
        validated = finished(validate)
        assert validated.valid and validated.value == descriptor and validate.stopped
        prepare = file_worker.AvatarFileTask("prepare",
            (validated.value, ("ParamBodyAngleX", "ParamAngleX"), root, owned), timeout=5.0)
        prepared = finished(prepare)
        assert prepared.valid and prepare.stopped and prepared.value._directory == owned
        lease = prepared.value
        assert json.loads(lease.descriptor.physics_json)["PhysicsSettings"][0]["Output"][0]["Weight"] == 35
        lease._cleanup_task = object()
        cleanup = file_worker.AvatarFileTask("cleanup", (lease,), timeout=5.0)
        result = finished(cleanup)
        assert result.valid and result.value is True and cleanup.stopped
        assert not owned.exists() and before == {path: path.read_bytes() for path in descriptor.references}
    finally:
        assert validate.close()
        if prepare:
            assert prepare.close()
        if cleanup:
            assert cleanup.close()


def test_descriptor_bounds_and_invalid_timeout_fail_without_process_start(monkeypatch, descriptor):
    monkeypatch.setattr(file_worker.mp, "get_context", lambda _: pytest.fail("Process was started"))
    invalid = replace(descriptor, references=(descriptor.references[0],) * (file_worker.MAX_REFERENCES + 1))
    task = file_worker.AvatarFileTask("prepare", (invalid, (), descriptor.path.parent,
                                                 descriptor.path.parent / "owned"))
    try:
        assert finished(task) == file_worker.AvatarFileResult(False, "invalid_request")
        assert task.stopped
    finally:
        assert task.close()
    for timeout in (float("nan"), float("inf"), True, 0, 121):
        with pytest.raises(ValueError):
            file_worker.AvatarFileTask("validate", (descriptor.path,), timeout=timeout)


def _renderer_selection(tmp_path, *, bank_directory=False, manifest_hash="b"):
    value = {"backend": "native-core", "core_dll": str(tmp_path / "Core.dll"),
        "core_sha256": "a" * 64, "shader_dir": str(tmp_path / "shaders"),
        "bank_directory": str(tmp_path / "bank") if bank_directory else None,
        "bank": None, "framing": {"profile": "standard", "show_wings": True, "body_mode": "full"}}
    if bank_directory and manifest_hash is not None:
        from amika.avatar.bank_assets import BankFile, BankSelection, _manifest_hash, bank_selection_to_wire
        records = (BankFile("banks.json", 2, manifest_hash * 64), BankFile("effects.json", 2, "c" * 64))
        value["bank"] = bank_selection_to_wire(BankSelection(tmp_path / "bank", records, _manifest_hash(records)))
    return value


def _renderer_args(operation, tmp_path, selected):
    if operation == "renderer_read":
        return (tmp_path,)
    if operation == "renderer_prepare":
        return (selected,)
    return tmp_path, selected


@pytest.mark.parametrize("operation", ["renderer_read", "renderer_prepare", "renderer_save"])
def test_renderer_preferences_roundtrip_is_pure_bounded_and_owned(monkeypatch, tmp_path, operation):
    selected = _renderer_selection(tmp_path, bank_directory=True)
    args = _renderer_args(operation, tmp_path, selected)
    caller = get_ident()
    task, children = controller(monkeypatch, operation, args, _payload(operation, selected))
    try:
        result = finished(task)
        assert result.valid and result.value == selected and task.stopped
        child = children[0]
        assert child.start_thread != caller and child.closed and len(child.args) == 2
        request_args = file_worker._decode_request(child.request, operation)
        assert request_args == args
        result.value["framing"]["body_mode"] = "half"
        assert selected["framing"]["body_mode"] == "full"
        assert "Core.dll" not in repr(result)
    finally:
        assert task.close()


@pytest.mark.parametrize("operation", ["renderer_prepare", "renderer_save"])
@pytest.mark.parametrize("change", ["backend", "core_dll", "core_sha256", "shader_dir",
    "bank_directory", "framing", "bank_manifest"])
def test_renderer_reply_cannot_redirect_explicit_selection(monkeypatch, tmp_path, operation, change):
    selected = _renderer_selection(tmp_path, bank_directory=True)
    reply = deepcopy(selected)
    if change == "backend":
        reply = {"backend": "legacy"}
    elif change == "bank_directory":
        reply["bank_directory"] = reply["bank"]["directory"] = str(tmp_path / "unselected")
    elif change == "framing":
        reply["framing"]["body_mode"] = "half"
    elif change == "bank_manifest":
        reply = _renderer_selection(tmp_path, bank_directory=True, manifest_hash="d")
    elif change == "core_sha256":
        reply[change] = "d" * 64
    else:
        reply[change] = str(tmp_path / "unselected")
    task, children = controller(monkeypatch, operation, _renderer_args(operation, tmp_path, selected),
        _payload(operation, reply))
    try:
        assert finished(task) == file_worker.AvatarFileResult(False, "worker_protocol")
        assert task.stopped
    finally:
        assert task.close()


@pytest.mark.parametrize("operation", ["renderer_prepare", "renderer_save"])
def test_new_bank_manifest_may_be_created_only_for_explicit_directory(monkeypatch, tmp_path, operation):
    selected = _renderer_selection(tmp_path, bank_directory=True, manifest_hash=None)
    prepared = _renderer_selection(tmp_path, bank_directory=True)
    task, children = controller(monkeypatch, operation, _renderer_args(operation, tmp_path, selected),
        _payload(operation, prepared))
    try:
        assert finished(task).value == prepared and selected["bank"] is None and task.stopped
    finally:
        assert task.close()


@pytest.mark.parametrize("operation", ["renderer_read", "renderer_prepare", "renderer_save"])
@pytest.mark.parametrize("change", ["null", "missing_bank", "bank_array", "extra", "relative_dll"])
def test_renderer_reply_rejects_null_or_unprepared_selection(monkeypatch, tmp_path, operation, change):
    selected = _renderer_selection(tmp_path, bank_directory=True)
    data = json.loads(_payload(operation, selected))
    if change == "null":
        data["value"] = None
    elif change == "missing_bank":
        data["value"]["bank"] = None
    elif change == "bank_array":
        data["value"]["bank"] = list(data["value"]["bank"].items())
    elif change == "extra":
        data["value"]["credentials"] = "cannot be renderer preferences"
    else:
        data["value"]["core_dll"] = "relative.dll"
    task, children = controller(monkeypatch, operation, _renderer_args(operation, tmp_path, selected),
        file_worker._encode(data))
    try:
        assert finished(task) == file_worker.AvatarFileResult(False, "worker_protocol")
        assert task.stopped
    finally:
        assert task.close()


@pytest.mark.parametrize("operation", ["renderer_read", "renderer_prepare", "renderer_save"])
def test_child_encoder_rejects_incomplete_success_dto(tmp_path, operation):
    for value in (None, _renderer_selection(tmp_path, bank_directory=True, manifest_hash=None)):
        with pytest.raises(file_worker.FileWireError):
            file_worker._response_data(operation, file_worker.AvatarFileResult(True, "ok", value))


@pytest.mark.parametrize("operation", ["renderer_prepare", "renderer_save"])
def test_null_selection_cannot_cross_untrusted_request_boundary(tmp_path, operation):
    args = {"selection": None}
    if operation == "renderer_save":
        args["data_root"] = str(tmp_path)
    payload = file_worker._encode({"version": 1, "operation": operation, "args": args})
    with pytest.raises(file_worker.FileWireError) as error:
        file_worker._decode_request(payload, operation)
    assert error.value.code == "invalid_request"


@pytest.mark.parametrize("operation,args", [("renderer_read", ()), ("renderer_read", ("relative",)),
    ("renderer_save", ("relative", {"backend": "legacy"})),
    ("renderer_prepare", ([],)), ("renderer_prepare", ({"backend": "legacy", "secret": "private"},)),
    ("setup_avatar_save", ("relative", "relative.model3.json"))])
def test_invalid_preference_and_setup_requests_never_start_child(monkeypatch, operation, args):
    monkeypatch.setattr(file_worker.mp, "get_context", lambda _: pytest.fail("Invalid request started child"))
    task = file_worker.AvatarFileTask(operation, args)
    try:
        assert finished(task) == file_worker.AvatarFileResult(False, "invalid_request")
        assert task.stopped
    finally:
        assert task.close()


def test_real_legacy_renderer_save_read_prepare_use_owned_file_children(tmp_path):
    selected = {"backend": "legacy"}
    for operation in ("renderer_read", "renderer_save", "renderer_prepare", "renderer_read"):
        task = file_worker.AvatarFileTask(operation, _renderer_args(operation, tmp_path, selected), timeout=5)
        try:
            assert task.wait(5)
            assert task.result.valid and task.result.value == selected and task.stopped
        finally:
            assert task.close()
    assert json.loads((tmp_path / "avatar-renderer.json").read_bytes()) == {"version": 1, "selection": selected}
    assert sorted(path.name for path in tmp_path.iterdir()) == ["avatar-renderer.json"]


def test_setup_avatar_save_roundtrip_validates_and_preserves_other_setup_fields(descriptor, tmp_path):
    from amika.core.paths import AppPaths
    from amika.setup.progress import SetupProgress
    root = tmp_path / "data"
    progress = SetupProgress(AppPaths(root))
    progress.complete("language", language="en")
    before = {path: path.read_bytes() for path in descriptor.references}
    task = file_worker.AvatarFileTask("setup_avatar_save", (root, descriptor.path), timeout=5)
    try:
        assert task.wait(5)
        assert task.result.valid and task.result.value == descriptor and task.stopped
        assert progress.read() == {"schemaVersion": 1, "language": "en",
            "avatarPath": str(descriptor.path), "completedSteps": ["language", "avatar"]}
        assert before == {path: path.read_bytes() for path in descriptor.references}
    finally:
        assert task.close()


def test_setup_avatar_save_invalid_model_preserves_progress_and_selected_files(descriptor, tmp_path):
    from amika.core.paths import AppPaths
    from amika.setup.progress import SetupProgress
    root = tmp_path / "data"
    progress = SetupProgress(AppPaths(root))
    progress.complete("language", language="en")
    previous = progress.path.read_bytes()
    malformed = descriptor.path.parent / "bad.model3.json"
    malformed.write_text("{}", encoding="utf-8")
    task = file_worker.AvatarFileTask("setup_avatar_save", (root, malformed), timeout=5)
    try:
        assert task.wait(5)
        assert task.result == file_worker.AvatarFileResult(False, "invalid_model") and task.stopped
        assert progress.path.read_bytes() == previous and malformed.read_text(encoding="utf-8") == "{}"
    finally:
        assert task.close()


def test_setup_avatar_save_refuses_redirected_descriptor_in_response(monkeypatch, descriptor, tmp_path):
    unexpected = replace(descriptor, path=descriptor.path.parent / "other.model3.json")
    task, children = controller(monkeypatch, "setup_avatar_save", (tmp_path, descriptor.path),
        _payload("setup_avatar_save", unexpected))
    try:
        assert finished(task) == file_worker.AvatarFileResult(False, "worker_protocol")
        assert task.stopped
    finally:
        assert task.close()


def test_setup_save_never_resolves_paths_or_loads_progress_in_caller(monkeypatch, descriptor, tmp_path):
    def unavailable(*args, **kwargs):
        pytest.fail("Pure setup request/response attempted filesystem access")

    from pathlib import Path
    monkeypatch.setattr(Path, "resolve", unavailable)
    monkeypatch.setattr(Path, "stat", unavailable)
    args = tmp_path, descriptor.path
    payload = file_worker._encode(file_worker._request_data("setup_avatar_save", args))
    assert file_worker._decode_request(payload, "setup_avatar_save") == args
    assert file_worker._decode_result(_payload("setup_avatar_save", descriptor), "setup_avatar_save", args).value == descriptor


@pytest.mark.parametrize("problem", ["corrupt_progress", "busy_writer"])
def test_setup_save_preserves_unrecoverable_progress_and_writer_ownership(descriptor, tmp_path, problem):
    from amika.core.paths import AppPaths
    from amika.setup.progress import SetupProgress
    root = tmp_path / "data"
    progress = SetupProgress(AppPaths(root))
    progress.complete("language", language="en")
    if problem == "corrupt_progress":
        progress.path.write_bytes(b"corrupt progress must remain recoverable")
    else:
        progress.path.with_name("setup-progress.json.lock").write_bytes(b"unknown owner")
    before = {path.name: path.read_bytes() for path in root.iterdir()}
    task = file_worker.AvatarFileTask("setup_avatar_save", (root, descriptor.path), timeout=5)
    try:
        assert task.wait(5) and not task.result.valid and task.result.value is None and task.stopped
        assert before == {path.name: path.read_bytes() for path in root.iterdir()}
    finally:
        assert task.close()


def test_setup_child_rejects_canonical_alias_before_saving_progress(monkeypatch, descriptor, tmp_path):
    selected_alias = descriptor.path.parent / "alias" / "Witch.model3.json"
    # A fixture supplies the different resolved descriptor. Neither aliases nor
    # actual model files need to be created to verify the child write boundary.
    monkeypatch.setattr(file_worker, "validate_model", lambda _: descriptor)
    root = tmp_path / "data"
    receiver, sender = socket.socketpair()
    worker = Thread(target=file_worker._run_file_task, args=(sender, "setup_avatar_save"))
    worker.start()
    try:
        request = file_worker._encode(file_worker._request_data("setup_avatar_save", (root, selected_alias)))
        file_worker.send_frame(receiver, request)
        receiver.shutdown(socket.SHUT_WR)
        payload = file_worker.receive_frame(receiver)
        result = file_worker._decode_result(payload, "setup_avatar_save", (root, selected_alias))
        assert result == file_worker.AvatarFileResult(False, "invalid_request")
        assert not root.exists()
    finally:
        receiver.close()
        worker.join(2)
        assert not worker.is_alive()
