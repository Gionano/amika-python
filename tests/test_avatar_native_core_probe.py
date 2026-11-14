"""Core-probe protocol/process fixtures; no Cubism DLL, model, or device use."""

import json
import os
import socket
import struct
from threading import Event, Thread, get_ident
import time
from types import SimpleNamespace

import pytest

from amika.avatar import file_worker, native_core_probe as probe
from amika.avatar.model import ModelDescriptor
from amika.avatar.physics import PreparedModel
from amika.avatar.snapshot import snapshot_placeholder
from amika.core.process_lifetime import ProcessLifetimeError


@pytest.fixture
def lease(tmp_path):
    selected = tmp_path / "selected"
    descriptor = ModelDescriptor(selected / "fixture.model3.json",
        (selected / "fixture.moc3", selected / "texture.png"), (), (), (), (),
        json.dumps({"Version": 3, "FileReferences": {"Moc": "fixture.moc3",
                                                   "Textures": ["texture.png"]}}))
    cache = tmp_path / "cache"
    return snapshot_placeholder(descriptor, cache, cache / ("amika-avatar-" + "d" * 32))


def _evidence():
    from amika.avatar.native_core import ABI_PROFILE
    return {"abi_profile": ABI_PROFILE, "core_version": 0x06000001,
        "moc_version": 4, "offscreen_count": 0, "parameter_readback": True,
        "parameter_count": 2, "part_count": 1, "drawable_count": 1,
        "evaluated_frames": 3, "frame_sha256": ["a" * 64, "b" * 64, "c" * 64],
        "vertex_sha256": ["d" * 64, "e" * 64, "f" * 64], "geometry_changed": True,
        "part_readback": True, "independent_tracks": True,
        "synthetic_parameter_curves": True, "model_closed": True,
        "native_rendering_verified": False, "full_animation_parity": False}


def _success():
    return {"valid": True, "code": "ok", "evidence": _evidence()}


def _failure(code):
    return {"valid": False, "code": code, "evidence": {}}


def _wire(data):
    payload = probe._encode(data)
    return struct.pack("!I", len(payload)) + payload


class FixtureProcess:
    """Virtual process with real socket transport and explicit failure controls."""

    def __init__(self, *, target, args, name, daemon, wire, running=False,
                 stoppable=True, exitcode=0, close_failures=0):
        self.args = args
        self.channel = args[0].dup()
        self.wire = wire
        self.running = running
        self.stoppable = stoppable
        self.exitcode = exitcode
        self.close_failures = close_failures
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
            raise OSError("Fixture handle close failed")
        self.channel.close()
        if self.thread:
            self.thread.join(1)
            assert not self.thread.is_alive()
        self.closed = True


def _controller(monkeypatch, lease, *, data=None, wire=None, **settings):
    children = []

    def construct(**kwargs):
        child = FixtureProcess(**kwargs, wire=wire if wire is not None else _wire(data),
                               **settings)
        children.append(child)
        return child

    monkeypatch.setattr(probe.mp, "get_context", lambda _: SimpleNamespace(Process=construct))
    monkeypatch.setattr(probe, "ensure_process_lifetime", lambda: None)
    task = probe.NativeCoreProbeTask(lease._cache_root / "Core.dll", "e" * 64, lease,
                                     timeout=2)
    return task, children


def _finished(task):
    assert task.wait(3)
    assert task.poll() and task.result is not None
    return task.result


def test_core_probe_success_uses_controller_io_and_only_socket_spawn_argument(monkeypatch, lease):
    caller = get_ident()
    task, children = _controller(monkeypatch, lease, data=_success())
    try:
        result = _finished(task)
        assert result.valid and result.code == "ok"
        child = children[0]
        assert child.start_thread != caller and len(child.args) == 1
        assert isinstance(child.args[0], socket.socket)
        assert probe._read_request(child.request)[2].descriptor == lease.descriptor
        assert result.evidence["synthetic_parameter_curves"] is True
        assert result.evidence["native_rendering_verified"] is False
        assert result.evidence["full_animation_parity"] is False
        assert "frame_sha256" not in repr(result)
        assert task.stopped and child.closed and not task.thread.daemon
    finally:
        assert task.close()


def test_success_is_not_published_before_worker_exit(monkeypatch, lease):
    task, children = _controller(monkeypatch, lease, data=_success(), running=True)
    try:
        deadline = time.monotonic() + 1
        while not children:
            assert time.monotonic() < deadline
            Event().wait(.001)
        assert children[0].started.wait(1)
        children[0].thread.join(1)
        assert task.result is None and not task.stopped
        children[0].alive = False
        assert _finished(task).valid
    finally:
        if children:
            children[0].alive = False
        assert task.close()


@pytest.mark.parametrize("problem", ["extra", "unknown_code", "failure_evidence",
    "duplicate", "nonfinite", "visual_pass", "parity_pass", "wrong_profile",
    "bool_count", "too_many_drawables", "missing_update", "bad_digest", "missing_close",
    "zero_part_count", "zero_drawable_count", "unknown_core_version"])
def test_untrusted_response_cannot_claim_native_or_visual_acceptance(monkeypatch, lease, problem):
    value = _success()
    if problem == "extra":
        value["private_geometry"] = [1, 2, 3]
    elif problem == "unknown_code":
        value["code"] = "unknown"
    elif problem == "failure_evidence":
        value.update(valid=False, code="core_failed")
    elif problem == "visual_pass":
        value["evidence"]["native_rendering_verified"] = True
    elif problem == "parity_pass":
        value["evidence"]["full_animation_parity"] = True
    elif problem == "wrong_profile":
        value["evidence"]["abi_profile"] = "unreviewed"
    elif problem == "bool_count":
        value["evidence"]["parameter_count"] = True
    elif problem == "too_many_drawables":
        value["evidence"]["drawable_count"] = 4097
    elif problem == "missing_update":
        value["evidence"]["evaluated_frames"] = 2
    elif problem == "bad_digest":
        value["evidence"]["frame_sha256"][0] = "not a hash"
    elif problem == "missing_close":
        value["evidence"]["model_closed"] = False
    elif problem == "zero_part_count":
        value["evidence"]["part_count"] = 0
    elif problem == "zero_drawable_count":
        value["evidence"]["drawable_count"] = 0
    elif problem == "unknown_core_version":
        value["evidence"]["core_version"] = 0
    payload = json.dumps(value).encode()
    if problem == "duplicate":
        payload = payload[:-1] + b',"valid":true}'
    elif problem == "nonfinite":
        payload = payload[:-1] + b',"private":NaN}'
    wire = struct.pack("!I", len(payload)) + payload
    task, _ = _controller(monkeypatch, lease, wire=wire)
    try:
        result = _finished(task)
        assert result == probe.NativeCoreProbeResult(False, "worker_protocol")
        assert task.stopped
    finally:
        assert task.close()


@pytest.mark.parametrize("payload", [b"", b"[]", b'{"a":1,"a":2}', b'{"v":Infinity}'])
def test_invalid_json_admission(payload):
    with pytest.raises(file_worker.FileWireError):
        probe._decode(payload)


def test_result_snapshots_evidence_and_export_returns_independent_json_copy():
    value = _success()
    result = probe._response(probe._encode(value))
    with pytest.raises(TypeError):
        result.evidence["full_animation_parity"] = True
    with pytest.raises(TypeError):
        result.evidence["frame_sha256"][0] = "f" * 64
    report = result.to_report()
    report["evidence"]["full_animation_parity"] = True
    report["evidence"]["frame_sha256"][0] = "f" * 64
    assert result.evidence["full_animation_parity"] is False
    assert result.evidence["frame_sha256"][0] == "a" * 64
    assert json.loads(json.dumps(result.to_report())) == value


def test_oversized_probe_json_is_rejected_before_decode_or_spawn(monkeypatch, lease):
    monkeypatch.setattr(probe, "MAX_PROBE_JSON", 64)
    with pytest.raises(file_worker.FileWireError):
        probe._decode(b" " * 65)
    with pytest.raises(file_worker.FileWireError):
        probe._encode({"padding": "x" * 65})
    monkeypatch.setattr(probe.mp, "get_context", lambda _: pytest.fail("unexpected spawn"))
    task = probe.NativeCoreProbeTask(lease._cache_root / "Core.dll", "e" * 64, lease)
    try:
        assert _finished(task).code == "worker_protocol"
        assert task.stopped
    finally:
        assert task.close()


@pytest.mark.parametrize("problem", ["relative_dll", "traversal", "wrong_suffix", "uppercase_hash",
                                      "non_snapshot", "external_reference", "extra_field"])
def test_request_admission_preserves_explicit_snapshot_and_artifact_selection(lease, problem):
    value = probe._request(lease._cache_root / "Core.dll", "e" * 64, lease)
    if problem == "relative_dll":
        value["dll"] = "Core.dll"
    elif problem == "traversal":
        value["dll"] = str(lease._cache_root / ".." / "Core.dll")
    elif problem == "wrong_suffix":
        value["dll"] = str(lease._cache_root / "Core.exe")
    elif problem == "uppercase_hash":
        value["sha256"] = "E" * 64
    elif problem == "non_snapshot":
        value["lease"] = file_worker.lease_to_wire(PreparedModel(lease.descriptor))
    elif problem == "external_reference":
        value["lease"]["descriptor"]["references"][0] = str(lease._cache_root / "outside.moc3")
    elif problem == "extra_field":
        value["license_accepted"] = True
    with pytest.raises(file_worker.FileWireError):
        probe._read_request(probe._encode(value))


def test_owned_process_protection_failure_prevents_native_worker_spawn(monkeypatch, lease):
    def fail():
        raise ProcessLifetimeError("job_assign")

    monkeypatch.setattr(probe, "ensure_process_lifetime", fail)
    monkeypatch.setattr(probe.mp, "get_context", lambda _: pytest.fail("unexpected spawn"))
    task = probe.NativeCoreProbeTask(lease._cache_root / "Core.dll", "e" * 64, lease)
    try:
        assert _finished(task) == probe.NativeCoreProbeResult(False, "ownership_failed")
        assert task.stopped
    finally:
        assert task.close()


def test_unconfirmed_handle_cleanup_refuses_success_and_retains_retry_ownership(monkeypatch, lease):
    task, children = _controller(monkeypatch, lease, data=_success(), close_failures=1)
    try:
        assert _finished(task) == probe.NativeCoreProbeResult(False, "cleanup_failed")
        assert task._process is children[0] and not task.stopped
        assert task.close() and task.stopped and children[0].closed
        assert task.result.code == "cleanup_failed"
    finally:
        assert task.close()


def test_cancelled_unreaped_child_stays_owned_until_cleanup_retry(monkeypatch, lease):
    task, children = _controller(monkeypatch, lease, data=_success(), running=True, stoppable=False)
    try:
        deadline = time.monotonic() + 1
        while not children:
            assert time.monotonic() < deadline
            Event().wait(.001)
        assert children[0].started.wait(1)
        task.cancel()
        assert _finished(task) == probe.NativeCoreProbeResult(False, "cancelled")
        assert not task.stopped and task._process is children[0]
        assert not task.close(timeout=.01)
        assert children[0].terminated and children[0].killed
        children[0].stoppable = True
        assert task.close() and task.stopped
    finally:
        if children:
            children[0].stoppable = True
        assert task.close()


def test_late_cancel_masks_completed_evidence(monkeypatch, lease):
    task, _ = _controller(monkeypatch, lease, data=_success())
    try:
        assert _finished(task).valid
        task.cancel()
        assert task.result == probe.NativeCoreProbeResult(False, "cancelled")
        assert task.stopped
    finally:
        assert task.close()


def _partial_then_stall(channel):
    file_worker.receive_frame(channel)
    channel.sendall(struct.pack("!I", 100) + b"partial")
    time.sleep(5)


def _crash(channel):
    file_worker.receive_frame(channel)
    os._exit(17)


@pytest.mark.parametrize("mode", ["timeout", "cancel", "crash"])
def test_real_child_partial_reply_cancel_or_crash_is_bounded_and_cleaned(lease, mode):
    task = probe.NativeCoreProbeTask(lease._cache_root / "Core.dll", "e" * 64, lease,
        timeout=1.0, worker_target=_crash if mode == "crash" else _partial_then_stall)
    started = time.monotonic()
    try:
        if mode == "cancel":
            while task._process is None or task._process.pid is None:
                assert time.monotonic() - started < 2
                Event().wait(.005)
            task.cancel()
        result = _finished(task)
        assert result.code == {"timeout": "timeout", "cancel": "cancelled", "crash": "worker_crash"}[mode]
        assert not result.valid and not result.evidence and task.stopped
        assert time.monotonic() - started < 3
    finally:
        assert task.close(timeout=2)


def test_unverified_header_worker_refuses_before_dll_or_snapshot_access(monkeypatch, lease):
    from amika.avatar import native_core, snapshot
    monkeypatch.setattr(native_core, "VERIFIED_HEADER_SHA256", None)
    monkeypatch.setattr(native_core.NativeCore, "from_dll",
                        lambda _: pytest.fail("native DLL must not load"))
    monkeypatch.setattr(snapshot, "pin_snapshot",
                        lambda _: pytest.fail("model files must not be opened"))
    client, worker = socket.socketpair()
    thread = Thread(target=probe._run_probe, args=(worker,), daemon=False)
    try:
        thread.start()
        file_worker.send_frame(client, probe._encode(probe._request(
            lease._cache_root / "does-not-exist.dll", "e" * 64, lease)),
            deadline=time.monotonic() + 2)
        client.shutdown(socket.SHUT_WR)
        data = file_worker.receive_frame(client, deadline=time.monotonic() + 2)
        assert probe._response(data) == probe.NativeCoreProbeResult(False, "header_unverified")
        thread.join(1)
        assert not thread.is_alive()
    finally:
        client.close()
        worker.close()
        thread.join(1)


class FixtureModel:
    moc_version = 4
    offscreen_count = 0

    def __init__(self, *, fail_update=False):
        from amika.avatar.native_motion import ParameterRange
        self.parameter_catalogue = {"ParamAngleX": ParameterRange(-30, 30, 0)}
        self.values = {"ParamAngleX": 0.0}
        self.parts = {"PartBody": 1.0}
        self.events = []
        self.current = False
        self.closed = False
        self.fail_update = fail_update

    def parameter_values(self):
        return dict(self.values)

    def part_opacities(self):
        return dict(self.parts)

    def set_part_opacity(self, identity, value):
        self.events.append(("part", identity, value))
        self.parts[identity] = value
        self.current = False

    def set_parameter(self, identity, value):
        self.events.append(("parameter", identity, value))
        self.values[identity] = value
        self.current = False

    def update(self):
        self.events.append(("update",))
        if self.fail_update:
            raise RuntimeError("fixture evaluation failure")
        self.current = True

    def drawables(self):
        assert self.current
        self.events.append(("drawables",))
        return (SimpleNamespace(index=0, opacity=1.0, dynamic_flags=1,
            render_order=0, vertices=((self.values["ParamAngleX"], 0.0),)),)

    def close(self):
        self.events.append(("close",))
        self.closed = True


class FixtureCore:
    version = 0x06000001

    def __init__(self, model):
        self.model = model
        self.created = []

    def create_model(self, moc):
        self.created.append(moc)
        return self.model


def test_same_model_track_and_geometry_proof_evaluates_before_read_and_closes():
    model = FixtureModel()
    core = FixtureCore(model)
    evidence = probe._evaluate(core, b"synthetic MOC fixture")
    assert core.created == [b"synthetic MOC fixture"]
    assert model.closed and model.parts == {"PartBody": 1.0}
    assert model.events[-1] == ("close",)
    assert model.events.count(("update",)) == model.events.count(("drawables",)) == 3
    for index, event in enumerate(model.events):
        if event == ("drawables",):
            assert model.events[index - 1] == ("update",)
    assert evidence["independent_tracks"] is True and evidence["part_readback"] is True
    assert len(set(evidence["frame_sha256"])) == 3
    assert set(evidence) == probe.FIELDS
    assert evidence["native_rendering_verified"] is False and evidence["full_animation_parity"] is False
    assert "vertices" not in evidence and "ParamAngleX" not in json.dumps(evidence)


def test_same_model_evaluation_failure_still_closes_model():
    model = FixtureModel(fail_update=True)
    with pytest.raises(RuntimeError, match="fixture evaluation"):
        probe._evaluate(FixtureCore(model), b"synthetic MOC fixture")
    assert model.closed and model.events[-1] == ("close",)
    assert ("drawables",) not in model.events


@pytest.mark.parametrize("missing", ["parts", "drawables", "parameter_range"])
def test_incomplete_model_cannot_claim_part_drawable_or_track_proof(missing):
    model = FixtureModel()
    if missing == "parts":
        model.parts = {}
    elif missing == "drawables":
        model.drawables = lambda: ()
    else:
        from amika.avatar.native_motion import ParameterRange
        model.parameter_catalogue = {"ParamAngleX": ParameterRange(0, 0, 0)}
    with pytest.raises(file_worker.FileWireError) as error:
        probe._evaluate(FixtureCore(model), b"synthetic MOC fixture")
    assert error.value.code == "proof_failed"
    assert model.closed and model.events[-1] == ("close",)


def test_native_close_failure_prevents_success_evidence():
    model = FixtureModel()

    def fail_close():
        raise RuntimeError("fixture native cleanup failure")

    model.close = fail_close
    with pytest.raises(RuntimeError, match="fixture native cleanup"):
        probe._evaluate(FixtureCore(model), b"synthetic MOC fixture")
    assert not model.closed


def test_parameter_write_failure_cannot_claim_same_model_proof():
    model = FixtureModel()
    model.set_parameter = lambda identity, value: None
    with pytest.raises(file_worker.FileWireError) as error:
        probe._evaluate(FixtureCore(model), b"synthetic MOC fixture")
    assert error.value.code == "proof_failed" and model.closed


def test_pose_parameter_prefers_standard_pose_over_unused_widest_range():
    from amika.avatar.native_motion import ParameterRange
    catalogue = {"Unused": ParameterRange(-1000, 1000, 0),
                 "ParamAngleX": ParameterRange(-30, 30, 0)}
    assert probe._pose_parameter(catalogue) == ("ParamAngleX", catalogue["ParamAngleX"])


def test_unchanged_vertices_cannot_claim_evaluated_pose_change():
    model = FixtureModel()
    model.drawables = lambda: (SimpleNamespace(index=0, opacity=1.0,
        dynamic_flags=1, render_order=0, vertices=((0.0, 0.0),)),)
    with pytest.raises(file_worker.FileWireError) as error:
        probe._evaluate(FixtureCore(model), b"synthetic MOC fixture")
    assert error.value.code == "proof_failed" and model.closed


def test_response_cannot_forge_changed_geometry_with_identical_vertex_hashes():
    response = _success()
    response["evidence"]["vertex_sha256"] = ["d" * 64] * 3
    with pytest.raises(file_worker.FileWireError):
        probe._response(probe._encode(response))


@pytest.mark.parametrize("timeout", [True, 0, .09, 121, float("nan"), float("inf")])
def test_invalid_timeout_is_rejected_synchronously(lease, timeout):
    with pytest.raises(ValueError):
        probe.NativeCoreProbeTask(lease._cache_root / "Core.dll", "e" * 64, lease,
                                  timeout=timeout)


def _cli_model(tmp_path):
    selected = tmp_path / "cli-selected"
    selected.mkdir()
    (selected / "fixture.moc3").write_bytes(b"MOC3 fixture only")
    (selected / "texture.png").write_bytes(b"fixture only")
    model = selected / "fixture.model3.json"
    model.write_text(json.dumps({"Version": 3, "FileReferences": {
        "Moc": "fixture.moc3", "Textures": ["texture.png"]}}), encoding="utf-8")
    return model


def _cli_module():
    import importlib.util
    from pathlib import Path
    spec = importlib.util.spec_from_file_location("amika_core_probe_cli",
        Path(__file__).resolve().parents[1] / "scripts" / "probe_native_core.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_cli_preparation_reads_selected_metadata_without_native_or_snapshot(monkeypatch, tmp_path):
    cli = _cli_module()
    model = _cli_model(tmp_path)
    report = tmp_path / "prepared.json"
    before = {path.name: path.read_bytes() for path in model.parent.iterdir()}
    monkeypatch.setattr(cli, "AvatarFileTask", lambda *a, **k: pytest.fail("no filesystem child"))
    monkeypatch.setattr(cli, "NativeCoreProbeTask", lambda *a, **k: pytest.fail("no Core child"))
    assert cli.main(["--prepare-only", "--model", str(model), "--report", str(report)]) == 0
    evidence = json.loads(report.read_text(encoding="utf-8"))
    assert evidence["prepared"] is True and evidence["code"] == "prepared_only"
    assert evidence["native_core_loaded"] is False and evidence["native_rendering_verified"] is False
    assert evidence["full_animation_parity"] is False
    assert before == {path.name: path.read_bytes() for path in model.parent.iterdir()}


def test_cli_header_gate_prevents_snapshot_or_dll_selection(monkeypatch, tmp_path):
    from amika.avatar import native_core
    cli = _cli_module()
    model = _cli_model(tmp_path)
    report = tmp_path / "blocked.json"
    data = tmp_path / "unused-cache"
    monkeypatch.setattr(native_core, "VERIFIED_HEADER_SHA256", None)
    monkeypatch.setattr(cli, "AvatarFileTask", lambda *a, **k: pytest.fail("no filesystem child"))
    monkeypatch.setattr(cli, "NativeCoreProbeTask", lambda *a, **k: pytest.fail("no Core child"))
    assert cli.main(["--model", str(model), "--report", str(report), "--dll",
                     str(tmp_path / "unavailable.dll"), "--sha256", "e" * 64,
                     "--data-dir", str(data)]) == 2
    evidence = json.loads(report.read_text(encoding="utf-8"))
    assert evidence["code"] == "header_unverified" and evidence["native_core_loaded"] is False
    assert not data.exists()


def test_cli_preserves_existing_report(tmp_path):
    cli = _cli_module()
    report = tmp_path / "existing.json"
    report.write_bytes(b"preserve this evidence")
    with pytest.raises(SystemExit):
        cli.main(["--prepare-only", "--model", str(_cli_model(tmp_path)),
                  "--report", str(report)])
    assert report.read_bytes() == b"preserve this evidence"


def test_cli_rejects_report_escape_before_reading_model(tmp_path):
    cli = _cli_module()
    with pytest.raises(SystemExit):
        cli.main(["--prepare-only", "--model", str(tmp_path / "missing.model3.json"),
                  "--report", str(tmp_path / ".." / "escaped.json")])


def test_cli_invalid_model_cannot_claim_preparation(tmp_path):
    cli = _cli_module()
    report = tmp_path / "invalid.json"
    assert cli.main(["--prepare-only", "--model", str(tmp_path / "missing.model3.json"),
                     "--report", str(report)]) == 1
    evidence = json.loads(report.read_text(encoding="utf-8"))
    assert evidence["prepared"] is False and evidence["native_core_loaded"] is False
    assert evidence["code"] == "invalid_model_or_storage"
