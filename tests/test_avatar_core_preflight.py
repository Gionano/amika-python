"""Deterministic Core preflight fixtures; no native DLL, devices, or providers."""

import builtins
from contextlib import contextmanager
from dataclasses import replace
import importlib
import json
from pathlib import Path
import socket
import struct
from threading import Event, Thread, get_ident
import time
from types import SimpleNamespace

import pytest

from amika.avatar import core_preflight as preflight, file_worker, native_core_probe
from amika.avatar.model import ModelDescriptor, validate_model


@pytest.fixture
def descriptor(tmp_path):
    (tmp_path / "avatar.moc3").write_bytes(b"MOC3 deterministic fixture")
    (tmp_path / "texture.png").write_bytes(b"unused texture fixture")
    path = tmp_path / "avatar.model3.json"
    path.write_text(json.dumps({"Version": 3, "FileReferences": {
        "Moc": "avatar.moc3", "Textures": ["texture.png"]}}), encoding="utf-8")
    return validate_model(path)


def _selection(descriptor):
    return {"dll": descriptor.path.parent / "Core.dll", "sha256": "a" * 64}


def _success(descriptor):
    return {"valid": True, "code": "ok", "digest": preflight._digest(descriptor),
            "parameters": ["ParamAngleX", "ParamBodyAngleY"]}


def _wire(data):
    payload = file_worker._encode(data)
    return struct.pack("!I", len(payload)) + payload


class FixtureModel:
    def __init__(self, events, parameters=("ParamAngleX", "ParamBodyAngleY"), close_error=False):
        self.events = events
        self.parameters = parameters
        self.close_error = close_error

    @property
    def parameter_catalogue(self):
        self.events.append("parameters")
        return self.parameters

    def close(self):
        self.events.append("model_close")
        if self.close_error:
            raise RuntimeError("private model cleanup diagnostic")


def _native_fixture(descriptor, *, parameters=("ParamAngleX", "ParamBodyAngleY"),
                    model_error=None, factory_error=None, close_error=False, pin_error=False,
                    admission_error=None):
    events = []

    @contextmanager
    def pin(dll, sha256, exports):
        assert dll == _selection(descriptor)["dll"] and sha256 == "a" * 64 and exports
        events.append("dll_pin")
        if admission_error:
            raise admission_error
        try:
            yield
        finally:
            events.append("dll_unpin")
            if pin_error:
                raise OSError("private pin cleanup diagnostic")

    def factory(dll):
        events.append("core_load")
        if factory_error:
            raise factory_error

        def create(moc):
            events.append(("create", moc))
            if model_error:
                raise model_error
            return FixtureModel(events, parameters, close_error)

        return SimpleNamespace(create_model=create)

    return events, {"core_factory": factory, "core_pin": pin}


def test_child_uses_immutable_metadata_and_closes_model_before_file_pins(descriptor, monkeypatch):
    from amika.avatar import snapshot
    descriptor.path.write_text('{"FileReferences":{"Moc":"outside.moc3"}}', encoding="utf-8")
    events, fixture = _native_fixture(descriptor)
    original_read = snapshot._read_pin

    @contextmanager
    def read_pin(path, **kwargs):
        assert path == descriptor.path.parent / "avatar.moc3"
        assert kwargs == {"snapshot_file": False}
        events.append("moc_pin")
        with original_read(path, **kwargs) as stream:
            yield stream
        events.append("moc_unpin")

    monkeypatch.setattr(snapshot, "_read_pin", read_pin)
    result = preflight._inspect_descriptor(descriptor, **_selection(descriptor), **fixture)
    assert result.valid and result.code == "ok" and result.parameter_count == 2
    assert result.parameter_ids == ("ParamAngleX", "ParamBodyAngleY")
    assert "ParamAngleX" not in repr(result)
    assert events == ["moc_pin", "dll_pin", "core_load",
        ("create", b"MOC3 deterministic fixture"), "parameters", "model_close",
        "dll_unpin", "moc_unpin"]


@pytest.mark.parametrize("settings,code", [
    ({"parameters": ()}, "invalid_model"),
    ({"parameters": ("duplicate", "duplicate")}, "invalid_model"),
    ({"parameters": ("bad\0id",)}, "invalid_model"),
    ({"parameters": ("x" * 257,)}, "invalid_model"),
    ({"close_error": True}, "cleanup_failed"),
    ({"pin_error": True}, "cleanup_failed"),
    ({"close_error": True, "pin_error": True}, "cleanup_failed"),
    ({"model_error": MemoryError("private allocation")}, "core_failed"),
    ({"factory_error": RuntimeError("private DLL")}, "core_failed"),
])
def test_child_failures_remove_parameter_ids_and_private_diagnostics(descriptor, settings, code):
    events, fixture = _native_fixture(descriptor, **settings)
    result = preflight._inspect_descriptor(descriptor, **_selection(descriptor), **fixture)
    assert not result.valid and result.code == code and not result.parameter_ids
    assert "private" not in repr(result)
    assert "dll_unpin" in events


@pytest.mark.parametrize("native_code,code", [
    ("invalid_moc", "invalid_model"),
    ("unsupported_moc_version", "invalid_model"),
    ("native_failed", "core_failed"),
])
def test_native_failures_have_safe_codes(descriptor, native_code, code):
    from amika.avatar.native_core import NativeCoreError
    _, fixture = _native_fixture(descriptor,
        model_error=NativeCoreError("private native diagnostic", code=native_code))
    result = preflight._inspect_descriptor(descriptor, **_selection(descriptor), **fixture)
    assert result == preflight.CorePreflightResult(False, code, preflight._digest(descriptor))


def test_native_admission_rejection_never_loads_core(descriptor):
    from amika.avatar.native_core_admission import NativeCoreAdmissionError
    events, fixture = _native_fixture(descriptor,
        admission_error=NativeCoreAdmissionError("core_hash_mismatch"))
    result = preflight._inspect_descriptor(descriptor, **_selection(descriptor), **fixture)
    assert not result.valid and result.code == "artifact_rejected"
    assert "core_load" not in events and not result.parameter_ids


@pytest.mark.parametrize("moc", ["../outside.moc3", "/absolute.moc3", "C:\\outside.moc3",
    "\\\\server\\share\\outside.moc3", "avatar.moc3:stream", "avatar\0.moc3", "", 1,
    "missing.moc3"])
def test_moc_selection_must_be_owned_and_relative_before_native_load(descriptor, moc):
    data = json.loads(descriptor.model_json)
    data["FileReferences"]["Moc"] = moc
    selected = replace(descriptor, model_json=json.dumps(data))
    events, fixture = _native_fixture(descriptor)
    result = preflight._inspect_descriptor(selected, **_selection(descriptor), **fixture)
    assert not result.valid and result.code == "invalid_descriptor"
    assert not events and not result.parameter_ids


def test_nested_moc_ancestry_remains_pinned_until_model_close(descriptor, monkeypatch):
    from amika.avatar import physics
    nested = descriptor.path.parent / "assets"
    nested.mkdir()
    moc = nested / "avatar.moc3"
    moc.write_bytes(b"MOC3 nested fixture")
    data = json.loads(descriptor.model_json)
    data["FileReferences"]["Moc"] = "assets\\avatar.moc3"
    selected = replace(descriptor, model_json=json.dumps(data), references=(moc,))
    events, fixture = _native_fixture(selected)
    original_pin = physics._pin_cache

    @contextmanager
    def pin(path, **kwargs):
        assert path == nested and not kwargs
        events.append("ancestry_pin")
        with original_pin(path):
            yield
        events.append("ancestry_unpin")

    monkeypatch.setattr(physics, "_pin_cache", pin)
    result = preflight._inspect_descriptor(selected, **_selection(selected), **fixture)
    assert result.valid
    assert events[0] == "ancestry_pin" and events[-1] == "ancestry_unpin"
    assert events.index("model_close") < events.index("ancestry_unpin")


@pytest.mark.parametrize("content", [b"", b"MOC", b"wrong header"])
def test_invalid_moc_bytes_are_rejected_before_dll_admission(descriptor, content):
    (descriptor.path.parent / "avatar.moc3").write_bytes(content)
    events, fixture = _native_fixture(descriptor)
    result = preflight._inspect_descriptor(descriptor, **_selection(descriptor), **fixture)
    assert not result.valid and result.code == "invalid_model" and not events


def test_moc_byte_limit_is_enforced_before_native_allocation(descriptor, monkeypatch):
    monkeypatch.setattr(preflight, "MAX_MOC_BYTES", 4)
    events, fixture = _native_fixture(descriptor)
    result = preflight._inspect_descriptor(descriptor, **_selection(descriptor), **fixture)
    assert not result.valid and result.code == "invalid_model" and not events


def test_changed_read_identity_is_rejected_before_dll_load(descriptor, monkeypatch):
    from amika.avatar import snapshot
    identities = iter([("before",), ("after",)])
    monkeypatch.setattr(snapshot, "_identity", lambda _: next(identities))
    events, fixture = _native_fixture(descriptor)
    result = preflight._inspect_descriptor(descriptor, **_selection(descriptor), **fixture)
    assert not result.valid and result.code == "invalid_model" and not events


def test_asset_pin_cleanup_failure_clears_an_otherwise_valid_catalogue(descriptor, monkeypatch):
    from amika.avatar import snapshot
    original_pin = snapshot._read_pin

    @contextmanager
    def pin(path, **kwargs):
        with original_pin(path, **kwargs) as stream:
            yield stream
        raise OSError("private cleanup diagnostic")

    monkeypatch.setattr(snapshot, "_read_pin", pin)
    _, fixture = _native_fixture(descriptor)
    result = preflight._inspect_descriptor(descriptor, **_selection(descriptor), **fixture)
    assert not result.valid and result.code == "cleanup_failed" and not result.parameter_ids


def test_header_gate_prevents_asset_reads_and_native_load(descriptor, monkeypatch):
    from amika.avatar import native_core, snapshot
    monkeypatch.setattr(native_core, "VERIFIED_HEADER_SHA256", None)
    monkeypatch.setattr(snapshot, "_read_pin", lambda *a, **k: pytest.fail("asset read"))
    events, fixture = _native_fixture(descriptor)
    result = preflight._inspect_descriptor(descriptor, **_selection(descriptor), **fixture)
    assert not result.valid and result.code == "header_unverified" and not events


def test_request_admission_and_descriptor_digest_are_pure(descriptor, monkeypatch):
    monkeypatch.setattr(Path, "resolve", lambda *a, **k: pytest.fail("parent path resolution"))
    monkeypatch.setattr(Path, "open", lambda *a, **k: pytest.fail("parent file I/O"))
    selection = _selection(descriptor)
    request = preflight._request(selection["dll"], selection["sha256"], descriptor)
    admitted = preflight._read_request(file_worker._encode(request))
    assert admitted == (selection["dll"], selection["sha256"], descriptor)


@pytest.mark.parametrize("problem", ["unknown_field", "duplicate", "digest", "hash",
    "relative_dll", "descriptor_field", "nonfinite", "nonobject"])
def test_request_rejects_ambiguous_or_unadmitted_data(descriptor, problem):
    request = preflight._request(**{**_selection(descriptor), "descriptor": descriptor})
    if problem == "unknown_field":
        request["private"] = "path"
    elif problem == "digest":
        request["digest"] = "0" * 64
    elif problem == "hash":
        request["sha256"] = "A" * 64
    elif problem == "relative_dll":
        request["dll"] = "Core.dll"
    elif problem == "descriptor_field":
        request["descriptor"]["unknown"] = 1
    payload = file_worker._encode(request)
    if problem == "duplicate":
        payload = payload[:-1] + b',"digest":"duplicate"}'
    elif problem == "nonfinite":
        payload = payload[:-1] + b',"extra":NaN}'
    elif problem == "nonobject":
        payload = b"[]"
    with pytest.raises(file_worker.FileWireError):
        preflight._read_request(payload)


@pytest.mark.parametrize("problem", ["extra", "duplicate", "nonfinite", "wrong_digest",
    "unknown_code", "valid_code", "failure_parameters", "empty", "repeated", "nul",
    "long", "nonstring", "too_many", "too_large", "bool_valid"])
def test_result_admission_rejects_malformed_or_stale_catalogues(descriptor, problem):
    data = _success(descriptor)
    if problem == "extra":
        data["private"] = "path"
    elif problem == "wrong_digest":
        data["digest"] = "0" * 64
    elif problem == "unknown_code":
        data["code"] = "unknown"
    elif problem == "valid_code":
        data["code"] = "invalid_model"
    elif problem == "failure_parameters":
        data.update(valid=False, code="invalid_model")
    elif problem == "bool_valid":
        data["valid"] = 1
    elif problem in {"empty", "repeated", "nul", "long", "nonstring", "too_many"}:
        data["parameters"] = {"empty": [], "repeated": ["x", "x"], "nul": ["x\0"],
            "long": ["x" * 257], "nonstring": [1],
            "too_many": [str(i) for i in range(preflight.MAX_PARAMETERS + 1)]}[problem]
    payload = file_worker._encode(data)
    if problem == "duplicate":
        payload = payload[:-1] + b',"valid":true}'
    elif problem == "nonfinite":
        payload = payload[:-1] + b',"private":Infinity}'
    elif problem == "too_large":
        payload = b" " * (preflight.MAX_RESULT_BYTES + 1)
    with pytest.raises(file_worker.FileWireError) as error:
        preflight._decode_result(payload, preflight._digest(descriptor))
    assert error.value.code == "worker_protocol"


def test_core_preflight_import_does_not_import_the_legacy_binding(monkeypatch):
    original = builtins.__import__

    def guarded(name, *args, **kwargs):
        assert name not in {"binding", "preflight", "live2d", "live2d.v3"}
        return original(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", guarded)
    importlib.reload(preflight)


class FixtureProcess:
    """Socket-backed virtual process with retained teardown failure controls."""

    def __init__(self, *, target, args, name, daemon, wire, running=False,
                 stoppable=True, exitcode=0, close_failures=0, read_request=True):
        self.args = args
        self.channel = args[0].dup()
        self.wire = wire
        self.running = running
        self.stoppable = stoppable
        self.exitcode = exitcode
        self.close_failures = close_failures
        self.read_request = read_request
        self.alive = False
        self.pid = None
        self.closed = self.terminated = self.killed = False
        self.request = None
        self.started = Event()
        self.thread = None
        self.start_thread = None

    def _serve(self):
        try:
            self.request = file_worker.receive_frame(self.channel,
                deadline=time.monotonic() + 2)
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
        if self.read_request:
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
        assert not self.alive
        if self.close_failures:
            self.close_failures -= 1
            raise OSError("private handle cleanup diagnostic")
        self.channel.close()
        if self.thread:
            self.thread.join(1)
            assert not self.thread.is_alive()
        self.closed = True


def _controller(monkeypatch, descriptor, *, wire=None, timeout=2.0, **settings):
    children = []

    def construct(**kwargs):
        child = FixtureProcess(**kwargs, wire=wire if wire is not None else
                               _wire(_success(descriptor)), **settings)
        children.append(child)
        return child

    monkeypatch.setattr(native_core_probe.mp, "get_context", lambda _: SimpleNamespace(Process=construct))
    monkeypatch.setattr(native_core_probe, "ensure_process_lifetime", lambda: None)
    task = preflight.CoreModelPreflight(descriptor, **_selection(descriptor), timeout=timeout)
    return task, children


def _finished(task):
    assert task.wait(3) and task.poll() and task.result is not None
    return task.result


def _child(children):
    deadline = time.monotonic() + 1
    while not children:
        assert time.monotonic() < deadline
        Event().wait(.001)
    assert children[0].started.wait(1)
    return children[0]


def test_supervised_success_spawns_only_a_socket_and_preserves_closed_result(descriptor, monkeypatch):
    caller = get_ident()
    task, children = _controller(monkeypatch, descriptor)
    try:
        result = _finished(task)
        assert result.valid and result.parameter_count == 2
        child = children[0]
        assert child.start_thread != caller and len(child.args) == 1
        assert isinstance(child.args[0], socket.socket)
        assert preflight._read_request(child.request)[2] == descriptor
        assert task.stopped and child.closed and not task.thread.daemon
        assert task.close() and task.result == result
    finally:
        assert task.close()


def test_success_waits_for_eof_exit_and_handle_cleanup(descriptor, monkeypatch):
    task, children = _controller(monkeypatch, descriptor, running=True)
    try:
        child = _child(children)
        child.thread.join(1)
        assert task.result is None and not task.stopped
        child.alive = False
        assert _finished(task).valid and task.stopped and child.closed
    finally:
        if children:
            children[0].alive = False
        assert task.close()


@pytest.mark.parametrize("problem,code", [("crash", "worker_crash"),
    ("truncated", "worker_protocol"), ("oversized", "worker_protocol"),
    ("trailing", "worker_protocol"), ("digest", "worker_protocol")])
def test_crash_and_malformed_transport_cannot_publish_success(descriptor, monkeypatch, problem, code):
    data = _success(descriptor)
    if problem == "digest":
        data["digest"] = "0" * 64
    wire = _wire(data)
    if problem == "truncated":
        wire = wire[:-3]
    elif problem == "oversized":
        wire = struct.pack("!I", file_worker.MAX_FRAME_BYTES + 1)
    elif problem == "trailing":
        wire += b"unexpected"
    task, children = _controller(monkeypatch, descriptor, wire=wire,
        exitcode=0xC0000005 if problem == "crash" else 0)
    try:
        result = _finished(task)
        assert not result.valid and result.code == code and not result.parameter_ids
        assert task.stopped and children[0].closed
    finally:
        assert task.close()


@pytest.mark.parametrize("cancel", [False, True])
def test_deadline_and_cancel_reap_the_owned_child(descriptor, monkeypatch, cancel):
    task, children = _controller(monkeypatch, descriptor, running=True, timeout=.2)
    try:
        _child(children)
        if cancel:
            task.cancel()
        result = _finished(task)
        assert not result.valid and result.code == ("cancelled" if cancel else "timeout")
        assert not result.parameter_ids and task.stopped and children[0].terminated
    finally:
        assert task.close()


@pytest.mark.parametrize("cancel", [False, True])
def test_large_descriptor_send_is_cancellable_after_small_spawn(descriptor, monkeypatch, cancel):
    data = json.loads(descriptor.model_json)
    data["fixture_padding"] = "x" * (4 * 1024 * 1024)
    selected = replace(descriptor, model_json=json.dumps(data))
    task, children = _controller(monkeypatch, selected, timeout=.3,
        read_request=False, running=True)
    try:
        child = _child(children)
        assert len(child.args) == 1
        if cancel:
            task.cancel()
        result = _finished(task)
        assert result.code == ("cancelled" if cancel else "timeout")
        assert not result.valid and not result.parameter_ids
        assert task.stopped and child.terminated and child.closed
    finally:
        assert task.close()


def test_handle_cleanup_failure_stays_owned_until_close_retry(descriptor, monkeypatch):
    task, children = _controller(monkeypatch, descriptor, close_failures=2)
    try:
        result = _finished(task)
        child = children[0]
        assert not result.valid and result.code == "cleanup_failed" and not result.parameter_ids
        assert not task.stopped and task._process is child
        assert not task.close(.01) and task._process is child
        assert task.close(.01) and task.stopped and child.closed
        assert task.result == result
    finally:
        assert task.close()


def test_unreaped_child_retains_ownership_for_later_close(descriptor, monkeypatch):
    task, children = _controller(monkeypatch, descriptor, timeout=.1,
        running=True, stoppable=False)
    try:
        result = _finished(task)
        child = children[0]
        assert not result.valid and not result.parameter_ids and not task.stopped
        assert task._process is child and not task.close(.01)
        assert child.terminated and child.killed
    finally:
        if children:
            children[0].stoppable = True
        assert task.close()


def test_cancellation_also_invalidates_a_completed_catalogue(descriptor, monkeypatch):
    task, _ = _controller(monkeypatch, descriptor)
    try:
        assert _finished(task).valid
        task.cancel()
        assert task.result == preflight.CorePreflightResult(False, "cancelled", task.descriptor_digest)
    finally:
        assert task.close()


@pytest.mark.parametrize("timeout", [True, 0, .09, 61, float("nan"), float("inf")])
def test_invalid_timeout_is_rejected_before_controller_start(descriptor, monkeypatch, timeout):
    monkeypatch.setattr(native_core_probe.threading, "Thread", lambda **k: pytest.fail("started"))
    with pytest.raises(ValueError):
        preflight.CoreModelPreflight(descriptor, **_selection(descriptor), timeout=timeout)


def test_unvalidated_descriptor_fails_synchronously(monkeypatch):
    monkeypatch.setattr(native_core_probe.threading, "Thread", lambda **k: pytest.fail("started"))
    descriptor = ModelDescriptor(Path("relative.model3.json"), (), (), (), (), (), "{}")
    with pytest.raises(ValueError):
        preflight.CoreModelPreflight(descriptor, dll=Path("Core.dll"), sha256="a" * 64)
