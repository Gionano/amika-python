"""Native adapter/process fixtures; no model SDK or GPU is used by these tests."""

from dataclasses import replace
import json
from pathlib import Path
import struct
from threading import Event, Thread
from types import SimpleNamespace

import pytest

from amika.avatar import preflight
from amika.avatar.model import ModelDescriptor, validate_model


@pytest.fixture
def descriptor(tmp_path):
    (tmp_path / "avatar.moc3").write_bytes(b"MOC3 fixture")
    (tmp_path / "texture.png").write_bytes(b"texture fixture")
    path = tmp_path / "avatar.model3.json"
    path.write_text(json.dumps({"Version": 3, "FileReferences": {
        "Moc": "avatar.moc3", "Textures": ["texture.png"]}}), encoding="utf-8")
    return validate_model(path)


def module_fixture(events, *, consistent=True, parameters=("ParamAngleX", "ParamBodyAngleY"),
                   load_error=None, cleanup_error=False):
    class Model:
        def LoadFromJsonString(self, **kwargs):
            events.append(("load", kwargs))
            if load_error:
                raise load_error

        def IsV3(self):
            return True

        def HasMocConsistencyFromFile(self, path):
            events.append(("consistency", path))
            return consistent

        def GetParamIds(self):
            return parameters

        def __del__(self):
            events.append("destroy")

    def dispose():
        events.append("dispose")
        if cleanup_error:
            raise RuntimeError("private native diagnostic")

    return SimpleNamespace(Model=Model, enableLog=lambda enabled: events.append(("log", enabled)),
                           init=lambda: events.append("init"), dispose=dispose)


def test_native_preflight_uses_immutable_json_without_renderer_and_disposes_in_order(descriptor):
    # A later edit to source JSON cannot redirect this selected snapshot.
    descriptor.path.write_text("changed after validation", encoding="utf-8")
    events = []
    result = preflight._inspect_descriptor(descriptor, module_factory=lambda: module_fixture(events))
    assert result.valid and result.code == "ok"
    assert result.parameter_ids == ("ParamAngleX", "ParamBodyAngleY")
    assert result.parameter_count == 2
    assert "ParamAngleX" not in repr(result)
    assert events[2] == ("load", {"json_data": descriptor.model_json, "create_renderer": False,
                                  "root_path": descriptor.path.parent.as_posix()})
    assert events[-2:] == ["destroy", "dispose"]


@pytest.mark.parametrize("settings,code", [
    ({"consistent": False}, "invalid_model"),
    ({"parameters": ("duplicate", "duplicate")}, "invalid_model"),
    ({"parameters": ()}, "invalid_model"),
    ({"load_error": ValueError("private asset path")}, "invalid_model"),
    ({"cleanup_error": True}, "cleanup_failed"),
])
def test_native_rejection_and_cleanup_failure_cannot_publish_parameter_ids(descriptor, settings, code):
    result = preflight._inspect_descriptor(descriptor, module_factory=lambda: module_fixture([], **settings))
    assert not result.valid and result.code == code
    assert not result.parameter_ids
    assert "private" not in repr(result)


def test_moc_reference_escape_is_rejected_before_importing_native_binding(descriptor):
    data = json.loads(descriptor.model_json)
    data["FileReferences"]["Moc"] = "../outside.moc3"
    result = preflight._inspect_descriptor(replace(descriptor, model_json=json.dumps(data)),
                                           module_factory=lambda: pytest.fail("SDK imported"))
    assert not result.valid and result.code == "invalid_descriptor"


def _wire(descriptor, *, digest=None):
    data = json.dumps({"valid": True, "code": "ok",
                       "digest": digest or preflight._digest(descriptor),
                       "parameters": ["ParamAngleX"]}).encode()
    return struct.pack("!I", len(data)) + data


class Process:
    """Simulate spawn using only a duplicated IPC socket, never a child process."""

    def __init__(self, *, target, args, name, daemon, wire=None, exitcode=0,
                 running=False, stoppable=True, close_failures=0):
        self.channel = args[0].dup()
        self.spawn_args = args
        self.wire = wire
        self.exitcode = exitcode
        self.alive = running
        self.stoppable = stoppable
        self.started = Event()
        self.pid = None
        self.terminated = self.killed = False
        self.closed = False
        self.close_failures = close_failures
        self.close_attempts = 0
        self.response_thread = None

    def start(self):
        self.pid = 12345
        if self.wire is not None:
            assert len(self.spawn_args) == 1
            self.response_thread = Thread(target=self._respond, daemon=False)
            self.response_thread.start()
        self.started.set()

    def _respond(self):
        try:
            preflight.receive_frame(self.channel)
            self.channel.sendall(self.wire)
        except OSError:
            pass
        finally:
            self.channel.close()

    def is_alive(self):
        return self.alive

    def join(self, timeout):
        assert 0 <= timeout <= 2.0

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
            raise OSError("Fixture process handle close failed")
        self.channel.close()
        if self.response_thread is not None:
            self.response_thread.join(timeout=1.0)
            assert not self.response_thread.is_alive()
        self.closed = True


def controller(monkeypatch, descriptor, *, timeout=1.0, **settings):
    children = []

    def construct(**kwargs):
        child = Process(**kwargs, **settings)
        children.append(child)
        return child

    monkeypatch.setattr(preflight.mp, "get_context", lambda mode: SimpleNamespace(Process=construct))
    worker = preflight.NativeModelPreflight(descriptor, timeout=timeout)
    return worker, children


def finished(worker):
    worker.thread.join(timeout=2.0)
    assert not worker.thread.is_alive()
    assert worker.poll()
    return worker.result


def test_success_waits_for_clean_child_exit_and_close_preserves_completed_result(monkeypatch, descriptor):
    worker, children = controller(monkeypatch, descriptor, wire=_wire(descriptor), running=True)
    try:
        # Process start runs on the controller thread, outside the caller/GUI.
        assert worker.thread is not None
        for _ in range(1000):
            if children:
                break
            Event().wait(0.001)
        assert children
        assert children[0].started.wait(1.0)
        assert worker.result is None
        children[0].alive = False
        result = finished(worker)
        assert result.valid and result.parameter_count == 1
        assert worker.stopped and children[0].closed
        assert worker.close() and worker.result == result
    finally:
        worker.close()


@pytest.mark.parametrize("wire_kind,exitcode,code", [
    ("valid", 0xC0000005, "native_crash"),
    ("truncated", 0, "worker_protocol"),
    ("oversized", 0, "worker_protocol"),
    ("wrong_digest", 0, "worker_protocol"),
    ("not_json", 0, "worker_protocol"),
])
def test_crash_malformed_result_or_stale_descriptor_never_passes(monkeypatch, descriptor, wire_kind, exitcode, code):
    wire = {
        "valid": _wire(descriptor), "truncated": _wire(descriptor)[:-3],
        "oversized": struct.pack("!I", preflight.MAX_RESULT_BYTES + 1),
        "wrong_digest": _wire(descriptor, digest="0" * 64),
        "not_json": struct.pack("!I", 4) + b"nope",
    }[wire_kind]
    worker, children = controller(monkeypatch, descriptor, wire=wire, exitcode=exitcode)
    try:
        result = finished(worker)
        assert not result.valid and result.code == code
        assert not result.parameter_ids
        assert worker.stopped and children[0].closed
    finally:
        worker.close()


def test_native_timeout_reaps_only_owned_child(monkeypatch, descriptor):
    worker, children = controller(monkeypatch, descriptor, timeout=0.1, running=True)
    try:
        result = finished(worker)
        assert not result.valid and result.code == "timeout"
        assert worker.stopped and children[0].terminated
    finally:
        worker.close()


def test_socket_reset_preserves_observed_native_crash(monkeypatch, descriptor):
    def reset(*args):
        raise ConnectionResetError("synthetic native socket reset")

    monkeypatch.setattr(preflight, "send_frame", reset)
    worker, children = controller(monkeypatch, descriptor, exitcode=0xC0000005)
    try:
        result = finished(worker)
        assert not result.valid and result.code == "native_crash"
        assert worker.stopped and children[0].closed
        assert not children[0].terminated and not children[0].killed
    finally:
        worker.close()


@pytest.mark.parametrize("cancel", [False, True])
def test_large_request_to_unresponsive_bootstrap_is_bounded_and_owned(monkeypatch, descriptor, cancel):
    data = json.loads(descriptor.model_json)
    data["fixture_padding"] = "x" * (4 * 1024 * 1024)
    selected = replace(descriptor, model_json=json.dumps(data))
    worker, children = controller(monkeypatch, selected, timeout=0.3, running=True)
    try:
        for _ in range(1000):
            if children:
                break
            Event().wait(0.001)
        assert children and children[0].started.wait(1.0)
        assert len(children[0].spawn_args) == 1
        if cancel:
            worker.cancel()
        result = finished(worker)
        assert not result.valid and result.code == ("cancelled" if cancel else "timeout")
        assert worker.stopped and children[0].terminated and children[0].closed
        assert worker.close(timeout=0) and worker._process is None
    finally:
        worker.close()


def test_cancel_rejects_late_success_and_confirms_cleanup(monkeypatch, descriptor):
    worker, children = controller(monkeypatch, descriptor, wire=_wire(descriptor), running=True)
    try:
        worker.cancel()
        result = finished(worker)
        assert not result.valid and result.code == "cancelled"
        assert worker.stopped
        assert not children or children[0].closed
    finally:
        worker.close()


def test_unreaped_child_remains_owned_and_close_reports_failure(monkeypatch, descriptor):
    worker, children = controller(monkeypatch, descriptor, timeout=0.1, running=True, stoppable=False)
    try:
        result = finished(worker)
        assert not result.valid
        assert not worker.stopped
        assert not worker.close(timeout=0.01)
        assert worker._process is children[0]
        assert children[0].terminated and children[0].killed
    finally:
        children[0].stoppable = True
        assert worker.close()


@pytest.mark.parametrize("cancel", [False, True])
def test_stopped_child_handle_close_failure_is_retained_until_retry_succeeds(
        monkeypatch, descriptor, cancel):
    worker, children = controller(monkeypatch, descriptor, wire=_wire(descriptor), close_failures=2)
    try:
        result = finished(worker)
        child = children[0]
        assert not result.valid and result.code == "cleanup_failed"
        assert not result.parameter_ids
        assert worker.stopped and not child.closed and child.close_attempts == 1
        assert worker._process is child
        if cancel:
            worker.cancel()
        expected = "cancelled" if cancel else "cleanup_failed"
        monkeypatch.setattr(preflight, "_stop_child",
                            lambda *args: pytest.fail("Stopped child was terminated again"))
        assert not worker.close(timeout=0.01)
        assert worker.stopped and not child.closed and child.close_attempts == 2
        assert worker._process is child
        assert not worker.result.valid and worker.result.code == expected
        assert worker.close(timeout=0.01)
        assert child.closed and child.close_attempts == 3 and worker._process is None
        assert not worker.result.valid and worker.result.code == expected
        assert not worker.result.parameter_ids
    finally:
        assert worker.close()


def test_unvalidated_descriptor_and_unbounded_timeout_fail_before_start(monkeypatch):
    monkeypatch.setattr(preflight.threading, "Thread", lambda **_: pytest.fail("Controller started"))
    descriptor = ModelDescriptor(Path("relative.model3.json"), (), (), (), (), (), "{}")
    with pytest.raises(ValueError):
        preflight.NativeModelPreflight(descriptor)
    with pytest.raises(ValueError):
        preflight.NativeModelPreflight(descriptor, timeout=float("inf"))


@pytest.mark.skipif(__import__("os").name != "nt", reason="Windows detached console regression")
@pytest.mark.parametrize("module_name", ["amika.avatar.preflight", "amika.avatar.core_preflight"])
def test_detached_preflight_worker_exits_zero_after_stdout_output(module_name):
    import subprocess
    import sys

    code = (
        "import importlib, socket\n"
        f"mod = importlib.import_module({module_name!r})\n"
        "a, b = socket.socketpair()\n"
        "a.close()\n"
        "mod._run_preflight(b)\n"
        "print('vendor banner')\n"
    )
    proc = subprocess.Popen(
        [sys.executable, "-B", "-c", code],
        close_fds=True,
        creationflags=subprocess.DETACHED_PROCESS,
    )
    assert proc.wait(timeout=15) == 0
