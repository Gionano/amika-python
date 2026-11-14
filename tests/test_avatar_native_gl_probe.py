"""Bounded GL-probe protocol/process fixtures; no Core, GL, model, or devices."""

import json
import math
import os
from pathlib import Path
import socket
import struct
from threading import Event, Thread, get_ident
import time
from types import SimpleNamespace

import pytest

from amika.avatar import file_worker, native_core_probe as core_probe, native_gl_probe as probe
from amika.avatar.model import ModelDescriptor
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
    return {"core_version": 0x06000001, "parameter_count": 2, "drawable_count": 3,
        "offscreen_count": 0, "frames": 6, "evaluated_generations": [2, 4, 6],
        "frame_sha256": ["a" * 64, "b" * 64, "c" * 64],
        "vertex_sha256": ["d" * 64, "e" * 64, "f" * 64],
        "alpha_zero": 130200, "alpha_partial": 65100, "alpha_opaque": 65100,
        "width": 420, "height": 620, "device_pixel_ratio": 1.0,
        "draw_calls": 3, "mask_passes": 1, "framebuffer_restored": True,
        "capture_affinity_applied": False, "gl_resources_closed": True,
        "model_closed": True, "native_rendering_verified": True,
        "full_animation_parity": False, "physical_capture_verified": False,
        "mixed_dpi_verified": False, "screenshot_saved": False}


def _success():
    return {"valid": True, "code": "ok", "evidence": _evidence()}


def _wire(value):
    payload = core_probe._encode(value)
    return struct.pack("!I", len(payload)) + payload


class FixtureProcess:
    """A virtual process with real socket transport and controlled ownership."""

    def __init__(self, *, target, args, name, daemon, wire, held=False,
                 stoppable=True, exitcode=0, close_failures=0):
        self.args = args
        self.channel = args[0].dup()
        self.wire = wire
        self.held = held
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
            self.request = file_worker.receive_frame(self.channel, deadline=time.monotonic() + 2)
            self.channel.sendall(self.wire)
        except (OSError, file_worker.FileWireError):
            pass
        finally:
            self.channel.close()
            if not self.held:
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

    def kill(self):
        self.killed = True
        if self.stoppable:
            self.alive = False

    def close(self):
        assert not self.alive
        if self.close_failures:
            self.close_failures -= 1
            raise OSError("Fixture process handle close failed")
        self.channel.close()
        if self.thread:
            self.thread.join(1)
            assert not self.thread.is_alive()
        self.closed = True


def _controller(monkeypatch, lease, *, value=None, wire=None, screenshot=None,
                animate=False, **settings):
    children = []

    def construct(**kwargs):
        child = FixtureProcess(**kwargs, wire=wire if wire is not None else _wire(value),
                               **settings)
        children.append(child)
        return child

    monkeypatch.setattr(core_probe.mp, "get_context", lambda _: SimpleNamespace(Process=construct))
    monkeypatch.setattr(core_probe, "ensure_process_lifetime", lambda: None)
    task = probe.NativeGLProbeTask(lease._cache_root / "Core.dll", "e" * 64, lease,
        lease._cache_root / "selected-shaders", screenshot=screenshot, animate=animate, timeout=2)
    return task, children


def _finished(task):
    assert task.wait(3)
    assert task.poll() and task.result is not None
    return task.result


@pytest.mark.parametrize("animated_reply", [False, True])
def test_animation_controller_request_cannot_accept_an_ordinary_render_reply(monkeypatch, lease, animated_reply):
    value = _success()
    if animated_reply:
        value["evidence"].update(animation_components_verified=True, controller_evaluations=61,
            model_motion_count=0, synthetic_motion_count=2, model_expression_count=0,
            ignored_expression_parameters=0, physics_settings=0, physics_changed_parameters=0,
            body_physics_parameters=0,
            authored_motion_evaluated=True, authored_evaluations=61,
            scripted_speech_cues=1, authored_bank_loaded=False, device_playback_coupled=False,
            blink_parameters=0, breath_parameters=0, mouth_parameter_available=False,
            evaluated_generations=[1, 31, 61])
    task, children = _controller(monkeypatch, lease, value=value, animate=True)
    try:
        result = _finished(task)
        assert result.valid is animated_reply
        assert core_probe._decode(children[0].request)["animate"] is True
        assert task.stopped
        if not animated_reply:
            assert result.code == "worker_protocol" and not result.evidence
    finally:
        assert task.close()


def test_success_uses_bounded_controller_io_and_only_socket_spawn_argument(monkeypatch, lease):
    caller = get_ident()
    task, children = _controller(monkeypatch, lease, value=_success())
    try:
        result = _finished(task)
        assert result.valid and result.code == "ok"
        child = children[0]
        assert child.start_thread != caller
        assert len(child.args) == 1 and isinstance(child.args[0], socket.socket)
        request = core_probe._decode(child.request)
        assert set(request) == {"dll", "sha256", "lease", "shaders", "screenshot"}
        assert request["shaders"] == str(lease._cache_root / "selected-shaders")
        assert request["screenshot"] is None
        assert result.evidence["native_rendering_verified"] is True
        assert result.evidence["full_animation_parity"] is False
        assert result.evidence["physical_capture_verified"] is False
        assert result.evidence["mixed_dpi_verified"] is False
        assert "frame_sha256" not in repr(result)
        assert task.stopped and child.closed and not task.thread.daemon
    finally:
        assert task.close()


def test_success_waits_for_actual_child_exit(monkeypatch, lease):
    task, children = _controller(monkeypatch, lease, value=_success(), held=True)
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


def test_evidence_and_report_export_are_immutable_independent_snapshots():
    value = _success()
    result = probe._gl_response(core_probe._encode(value))
    value["evidence"]["evaluated_generations"][0] = 500
    value["evidence"]["frame_sha256"][0] = "f" * 64
    with pytest.raises(TypeError):
        result.evidence["full_animation_parity"] = True
    with pytest.raises(TypeError):
        result.evidence["evaluated_generations"][0] = 500
    exported = result.to_report()
    exported["evidence"]["evaluated_generations"][0] = 500
    exported["evidence"]["frame_sha256"][0] = "f" * 64
    assert result.evidence["evaluated_generations"] == (2, 4, 6)
    assert result.evidence["frame_sha256"][0] == "a" * 64
    assert json.loads(json.dumps(result.to_report())) == _success()


def test_response_accepts_matching_scaled_framebuffer_without_claiming_hardware_acceptance():
    value = _success()
    value["evidence"].update(width=630, height=930, device_pixel_ratio=1.5,
        alpha_zero=292950, alpha_partial=146475, alpha_opaque=146475)
    result = probe._gl_response(core_probe._encode(value))
    assert result.valid and result.evidence["mixed_dpi_verified"] is False


def test_response_refuses_consistent_pixel_totals_with_wrong_fixed_probe_framebuffer():
    value = _success()
    value["evidence"].update(width=2, height=2, alpha_zero=2, alpha_partial=1, alpha_opaque=1)
    with pytest.raises(file_worker.FileWireError):
        probe._gl_response(core_probe._encode(value))


@pytest.mark.parametrize("key,value", [
    ("core_version", 0), ("core_version", True), ("parameter_count", 0),
    ("parameter_count", 16385), ("drawable_count", 0), ("drawable_count", 4097),
    ("offscreen_count", 1), ("frames", 0), ("frames", 1), ("frames", 501),
    ("frames", True), ("width", 0), ("width", True), ("height", 8193),
    ("draw_calls", 0), ("draw_calls", 2000001), ("mask_passes", 65537),
    ("alpha_zero", 0), ("alpha_zero", 61), ("alpha_partial", -1),
    ("alpha_opaque", True), ("device_pixel_ratio", True),
    ("device_pixel_ratio", .249), ("device_pixel_ratio", 8.001),
    ("device_pixel_ratio", float("nan")), ("device_pixel_ratio", float("inf")),
    ("framebuffer_restored", False), ("gl_resources_closed", False),
    ("model_closed", False), ("native_rendering_verified", False),
    ("full_animation_parity", True), ("physical_capture_verified", True),
    ("mixed_dpi_verified", True), ("capture_affinity_applied", 1),
    ("screenshot_saved", "yes"), ("evaluated_generations", [1, 1, 2]),
    ("evaluated_generations", [4, 2, 6]), ("evaluated_generations", [1, 2]),
    ("evaluated_generations", [True, 2, 3]), ("evaluated_generations", [2, 4, 7]),
    ("frame_sha256", ["a" * 64] * 3), ("vertex_sha256", ["d" * 64] * 3),
    ("frame_sha256", ["a" * 64, "b" * 64]),
    ("vertex_sha256", ["d" * 64, "E" * 64, "f" * 64]),
    ("frame_sha256", [[], "b" * 64, "c" * 64]),
])
def test_forged_or_contradictory_rendering_evidence_is_refused(key, value):
    response = _success()
    response["evidence"][key] = value
    with pytest.raises(file_worker.FileWireError):
        probe._gl_response(json.dumps(response).encode("utf-8"))


@pytest.mark.parametrize("problem", ["extra", "missing", "failure_evidence", "unknown_code",
                                      "false_ok", "duplicate", "nonfinite", "list"])
def test_invalid_envelope_is_refused_as_protocol_error(monkeypatch, lease, problem):
    value = _success()
    if problem == "extra":
        value["private_geometry"] = []
    elif problem == "missing":
        del value["evidence"]["model_closed"]
    elif problem == "failure_evidence":
        value.update(valid=False, code="native_render_failed")
    elif problem == "unknown_code":
        value["code"] = "unknown"
    elif problem == "false_ok":
        value.update(valid=False, evidence={})
    payload = json.dumps(value).encode("utf-8")
    if problem == "duplicate":
        payload = payload[:-1] + b',"valid":true}'
    elif problem == "nonfinite":
        payload = payload[:-1] + b',"extra":Infinity}'
    elif problem == "list":
        payload = b"[]"
    task, _ = _controller(monkeypatch, lease,
                          wire=struct.pack("!I", len(payload)) + payload)
    try:
        assert _finished(task) == core_probe.NativeCoreProbeResult(False, "worker_protocol")
        assert task.stopped
    finally:
        assert task.close()


@pytest.mark.parametrize("code", ["native_render_failed", "unsupported_rendering", "cleanup_failed",
                                  "invalid_request", "header_unverified"])
def test_bounded_worker_failure_preserves_no_pass_evidence(code):
    result = probe._gl_response(core_probe._encode({"valid": False, "code": code, "evidence": {}}))
    assert result == core_probe.NativeCoreProbeResult(False, code)
    assert not result.evidence


def test_request_keeps_selected_shader_and_screenshot_paths(lease):
    screenshot = lease._cache_root / "new.png"
    value = probe._gl_request((lease._cache_root / "Core.dll", "e" * 64, lease),
        lease._cache_root / "selected-shaders", screenshot)
    assert value["screenshot"] == str(screenshot)
    assert value["shaders"] == str(lease._cache_root / "selected-shaders")
    reduced = {k: v for k, v in value.items() if k not in {"shaders", "screenshot"}}
    assert core_probe._read_request(core_probe._encode(reduced))[2].descriptor == lease.descriptor


def test_request_encoding_does_not_resolve_filesystem_paths(monkeypatch, lease):
    shader = lease._cache_root / "selected-shaders"
    screenshot = lease._cache_root / "new.png"
    repository = probe._repository()
    monkeypatch.setattr(probe, "_repository", lambda: repository)

    def fail_resolve(self, *args, **kwargs):
        pytest.fail("Request encoding must leave filesystem admission in the child")

    monkeypatch.setattr(Path, "resolve", fail_resolve)
    value = probe._gl_request((lease._cache_root / "Core.dll", "e" * 64, lease),
                             shader, screenshot)
    assert value["shaders"] == str(shader) and value["screenshot"] == str(screenshot)


@pytest.mark.parametrize("selected,suffix", [("relative", None), ("", None), (1, None),
    ("nul\0path", None), (str(Path(__file__).resolve().parents[1] / "outside"), None)])
def test_local_path_rejects_relative_invalid_or_outside_storage(selected, suffix):
    with pytest.raises(file_worker.FileWireError) as error:
        probe._local(selected, suffix)
    assert error.value.code == "invalid_request"


def test_request_rejects_traversal_and_wrong_screenshot_suffix(lease):
    with pytest.raises(file_worker.FileWireError):
        probe._gl_request((lease._cache_root / "Core.dll", "e" * 64, lease),
                         lease._cache_root / ".." / "shaders", None)
    with pytest.raises(file_worker.FileWireError):
        probe._gl_request((lease._cache_root / "Core.dll", "e" * 64, lease),
                         lease._cache_root / "shaders", lease._cache_root / "image.jpg")


def test_invalid_request_is_refused_before_child_spawn(monkeypatch, lease):
    monkeypatch.setattr(core_probe.mp, "get_context", lambda _: pytest.fail("unexpected spawn"))
    task = probe.NativeGLProbeTask(lease._cache_root / "Core.dll", "e" * 64, lease,
                                  "relative-shaders")
    try:
        assert _finished(task) == core_probe.NativeCoreProbeResult(False, "invalid_request")
        assert task.stopped
    finally:
        assert task.close()


def test_job_object_refusal_prevents_renderer_spawn(monkeypatch, lease):
    def fail():
        raise ProcessLifetimeError("job_assign")

    monkeypatch.setattr(core_probe, "ensure_process_lifetime", fail)
    monkeypatch.setattr(core_probe.mp, "get_context", lambda _: pytest.fail("unexpected spawn"))
    task = probe.NativeGLProbeTask(lease._cache_root / "Core.dll", "e" * 64, lease,
                                  lease._cache_root / "shaders")
    try:
        assert _finished(task) == core_probe.NativeCoreProbeResult(False, "ownership_failed")
        assert task.stopped
    finally:
        assert task.close()


def test_cleanup_failure_refuses_pass_and_keeps_process_for_retry(monkeypatch, lease):
    task, children = _controller(monkeypatch, lease, value=_success(), close_failures=1)
    try:
        assert _finished(task) == core_probe.NativeCoreProbeResult(False, "cleanup_failed")
        assert not task.stopped and task._process is children[0]
        assert task.close() and task.stopped and children[0].closed
        assert task.result.code == "cleanup_failed"
    finally:
        assert task.close()


def test_cancelled_unreaped_child_stays_owned_until_retry(monkeypatch, lease):
    task, children = _controller(monkeypatch, lease, value=_success(), held=True, stoppable=False)
    try:
        deadline = time.monotonic() + 1
        while not children:
            assert time.monotonic() < deadline
            Event().wait(.001)
        assert children[0].started.wait(1)
        task.cancel()
        assert _finished(task) == core_probe.NativeCoreProbeResult(False, "cancelled")
        assert not task.stopped and task._process is children[0]
        assert not task.close(timeout=.01)
        assert children[0].terminated and children[0].killed
        children[0].stoppable = True
        assert task.close() and task.stopped
    finally:
        if children:
            children[0].stoppable = True
        assert task.close()


def test_late_cancellation_masks_completed_rendering_evidence(monkeypatch, lease):
    task, _ = _controller(monkeypatch, lease, value=_success())
    try:
        assert _finished(task).valid
        task.cancel()
        assert task.result == core_probe.NativeCoreProbeResult(False, "cancelled")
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
def test_real_tiny_child_stall_cancel_and_crash_are_bounded_without_native_work(lease, mode):
    task = probe.NativeGLProbeTask(lease._cache_root / "Core.dll", "e" * 64, lease,
        lease._cache_root / "shaders", timeout=1,
        worker_target=_crash if mode == "crash" else _partial_then_stall)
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


def _drawable(points, opacity=1.):
    return SimpleNamespace(vertices=tuple(points), opacity=opacity)


def _transform(matrix, point):
    return matrix[0] * point[0] + matrix[12], matrix[5] * point[1] + matrix[13]


def test_fit_matrix_centers_model_preserves_pixel_aspect_and_keeps_margin():
    points = ((-5., -2.), (3., -2.), (3., 4.), (-5., 4.))
    matrix = probe.fit_matrix((_drawable(points),), 420, 620)
    assert len(matrix) == 16 and all(math.isfinite(v) for v in matrix)
    assert _transform(matrix, (-1., 1.)) == pytest.approx((0., 0.))
    assert matrix[0] * 420 == pytest.approx(matrix[5] * 620)
    transformed = [_transform(matrix, p) for p in points]
    assert max(abs(v) for p in transformed for v in p) == pytest.approx(.9)
    assert all(abs(v) <= .9 + 1e-12 for p in transformed for v in p)


def test_fit_matrix_ignores_fully_transparent_geometry():
    visible = _drawable(((-1., -2.), (1., 2.)))
    hidden = _drawable(((-100., -100.), (100., 100.)), opacity=0.)
    assert probe.fit_matrix((visible, hidden), 420, 620) == probe.fit_matrix((visible,), 420, 620)


@pytest.mark.parametrize("points", [(), ((0., 0.),), ((0., 0.), (0., 2.)),
    ((0., 0.), (2., 0.)), ((0., 0.), (float("nan"), 2.)),
    ((0., 0.), (float("inf"), 2.)), ((-1e308, -1.), (1e308, 1.)),
    ((0., 0.), (1e-320, 1e-320))])
def test_fit_matrix_refuses_empty_degenerate_nonfinite_or_overflowing_bounds(points):
    with pytest.raises(file_worker.FileWireError):
        probe.fit_matrix((_drawable(points),), 420, 620)


@pytest.mark.parametrize("width,height", [(0, 620), (-1, 620), (420, 0), (True, 620),
    (420, False), (420.0, 620), (float("nan"), 620), (420, float("inf")), (8193, 620)])
def test_fit_matrix_refuses_invalid_or_unbounded_viewport_dimensions(width, height):
    with pytest.raises(file_worker.FileWireError):
        probe.fit_matrix((_drawable(((-1., -1.), (1., 1.))),), width, height)
def test_launcher_rejects_core_artifacts_without_explicit_render_check():
    from amika.__main__ import main
    import pytest
    with pytest.raises(SystemExit):
        main(["--core-dll", "unselected.dll"])


def test_launcher_render_check_requires_explicit_models_artifacts_and_storage():
    from amika.__main__ import main
    import pytest
    with pytest.raises(SystemExit):
        main(["--native-core-render-probe"])


def test_launcher_dispatches_render_check_without_setup_or_user_state(monkeypatch, tmp_path):
    import json
    from amika.__main__ import main
    from amika.avatar import native_gl_probe
    from amika.ui import setup_window
    report = tmp_path / "launcher-native-render.json"
    calls = []

    def fake_render(*args, **kwargs):
        calls.append((args, kwargs))
        return {"valid": True, "code": "ok", "evidence": {},
                "workers_stopped": True, "snapshot_cleaned": True}

    monkeypatch.setattr(native_gl_probe, "render_probe", fake_render)
    monkeypatch.setattr(setup_window, "SetupWindow", lambda *a, **k: (_ for _ in ()).throw(AssertionError("setup must not start")))
    args = ["--native-core-render-probe", "--avatar", str(tmp_path / "explicit.model3.json"),
            "--core-dll", str(tmp_path / "explicit.dll"), "--core-sha256", "e" * 64,
            "--shader-dir", str(tmp_path / "explicit-shaders"), "--data-dir", str(tmp_path / "isolated"),
            "--report", str(report)]
    assert main(args) == 0 and len(calls) == 1
    assert json.loads(report.read_text(encoding="utf-8"))["workers_stopped"] is True
    with pytest.raises(SystemExit):
        main(args)
    assert len(calls) == 1

