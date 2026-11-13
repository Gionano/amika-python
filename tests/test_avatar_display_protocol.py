"""Display-command ownership fixtures; no renderer, native capture or devices."""

from collections import deque
from copy import deepcopy
import threading

import pytest
from PySide6.QtWidgets import QApplication

from amika.avatar import render_process
from amika.avatar.display_probe import validate_display_evidence
from amika.desktop.display import framebuffer_evidence
from amika.ui.avatar_proxy import NativeAvatarProxy


GEOMETRY = [10, 20, 420, 620]
TOKEN = "display-fixture-token"


def evidence(*, geometry=None, capture_passed=True):
    geometry = list(geometry or GEOMETRY)
    total = 320 * 480
    value = {"version": 1, "backend": "gdi-bitblt-captureblt",
        "scope": "owned_avatar_central_crop", "geometry": geometry,
        "device_pixel_ratio": 1.0, "framebuffer": framebuffer_evidence(geometry[2:], 1,
                                                                         geometry[2:]),
        "crop_size": [320, 480],
        "background": {"background_pixels": total, "total_pixels": total},
        "unprotected": {"background_pixels": total * 9 // 10, "total_pixels": total},
        "excluded": {"background_pixels": total if capture_passed else total // 2,
                     "total_pixels": total},
        "affinity_restored": True, "geometry_restored": True,
        "gdi_exclusion_verified": capture_passed, "all_capture_backends_verified": False,
        "error_code": None}
    assert validate_display_evidence(value) is value
    return value


def report(frames=2, *, geometry=None, visible=True):
    geometry = geometry or GEOMETRY
    return {"frames": frames, "error_type": None, "resource_cleanup_error_type": None,
            "renderer_visible": visible, "logical_position": list(geometry[:2]),
            "logical_size": list(geometry[2:]), "device_pixel_ratio": 1.0}


def ack(identity, *, frames=3, value=None, geometry=None):
    return render_process.RendererEvent("display_ack", {
        "id": identity, "report": report(frames, geometry=geometry),
        "evidence": value if value is not None else evidence()})


def wire_event(event, *, token=TOKEN):
    return {"token": token, "kind": event.kind, "payload": event.payload}


@pytest.mark.parametrize("geometry", [
    [-100000, 100000, 64, 2048], [0, 0, 2048, 64], GEOMETRY,
])
def test_explicit_display_geometry_uses_bounded_logical_renderer_coordinates(geometry):
    command = {"kind": "probe_display", "id": "probe-1", "geometry": tuple(geometry)}
    admitted = render_process._command(command)
    assert admitted == {**command, "geometry": geometry}
    command["geometry"] = [999, 999, 64, 64]
    assert admitted["geometry"] == geometry


@pytest.mark.parametrize("geometry", [
    None, [], [10, 20, 420], [10, 20, 420, 620, 1], [True, 20, 420, 620],
    [10, 20, 420.0, 620], [100001, 20, 420, 620], [10, -100001, 420, 620],
    [10, 20, 63, 620], [10, 20, 420, 2049],
])
def test_invalid_display_geometry_never_enters_the_renderer_command_queue(geometry):
    with pytest.raises(render_process.RenderWireError):
        render_process._command({"kind": "probe_display", "id": "probe-1", "geometry": geometry})


def test_display_command_requires_geometry_and_accepts_no_extra_targets():
    with pytest.raises(render_process.RenderWireError):
        render_process._command({"kind": "probe_display", "id": "probe-1"})
    with pytest.raises(render_process.RenderWireError):
        render_process._command({"kind": "probe_display", "id": "probe-1", "geometry": GEOMETRY,
                                 "hwnd": 1234})


def test_authenticated_display_ack_admits_metadata_without_any_capture_pixels():
    event = ack("probe-1")
    admitted = render_process._event(wire_event(event), TOKEN)
    assert admitted.kind == "display_ack" and admitted.payload == event.payload
    assert admitted.payload["evidence"]["gdi_exclusion_verified"]
    assert not admitted.payload["evidence"]["all_capture_backends_verified"]
    with pytest.raises(render_process.RenderWireError):
        render_process._event(wire_event(event, token="another-renderer"), TOKEN)


@pytest.mark.parametrize("field,value", [
    ("all_capture_backends_verified", True),
    ("physical_capture_verified", True),
    ("physical_aec_passed", True),
    ("pixels", b"unbounded screenshot"),
    ("version", True),
    ("backend", "windows-graphics-capture"),
    ("scope", "desktop"),
    ("device_pixel_ratio", float("nan")),
    ("crop_size", [513, 480]),
    ("crop_size", [320, 769]),
    ("crop_size", [True, 480]),
    ("affinity_restored", 1),
    ("geometry_restored", 1),
])
def test_false_physical_claims_and_unbounded_metadata_are_rejected(field, value):
    event = ack("probe-1")
    event.payload["evidence"][field] = value
    with pytest.raises(render_process.RenderWireError):
        render_process._event(wire_event(event), TOKEN)


def test_framebuffer_and_capture_claims_are_independently_recomputed():
    value = evidence()
    value["framebuffer"]["mixed_dpi_verified"] = True
    with pytest.raises(ValueError):
        validate_display_evidence(value)
    value = evidence()
    value["excluded"]["background_pixels"] //= 2
    with pytest.raises(ValueError):
        validate_display_evidence(value)
    value = evidence(capture_passed=False)
    assert validate_display_evidence(value)["gdi_exclusion_verified"] is False


@pytest.mark.parametrize("count", [-1, True, 320 * 480 + 1])
def test_invalid_sample_counts_cannot_support_a_capture_pass(count):
    value = evidence()
    value["background"]["background_pixels"] = count
    with pytest.raises(ValueError):
        validate_display_evidence(value)


@pytest.mark.parametrize("frame", [False, [], ""])
def test_failure_evidence_requires_a_dictionary_framebuffer(frame):
    value = evidence(capture_passed=False)
    value.update(error_code="capture_failed", framebuffer=frame)
    with pytest.raises(ValueError):
        validate_display_evidence(value)


def test_capture_failure_report_admits_empty_metadata_without_a_false_pass():
    value = evidence(capture_passed=False)
    value.update(error_code="capture_failed", framebuffer={}, crop_size=[0, 0])
    for key in ("background", "unprotected", "excluded"):
        value[key] = {"background_pixels": 0, "total_pixels": 0}
    assert validate_display_evidence(value)["gdi_exclusion_verified"] is False


@pytest.mark.parametrize("key", ["error_type", "resource_cleanup_error_type"])
def test_display_ack_with_native_renderer_failure_is_rejected_before_publication(key):
    event = ack("probe-1")
    event.payload["report"][key] = "NativeFailure"
    with pytest.raises(render_process.RenderWireError):
        render_process._event(wire_event(event), TOKEN)


class Process:
    def __init__(self):
        self.batches = []
        self.commands = []
        self.stopped = False
        self.cancelled = False
        self.send_allowed = True

    def poll(self):
        return self.batches.pop(0) if self.batches else ()

    def emit(self, *events):
        self.batches.append(events)

    def send(self, command):
        if not self.send_allowed or self.stopped or self.cancelled:
            return False
        try:
            value = dict(command)
            value.setdefault("id", "fixture-close")
            admitted = render_process._command(value)
        except (render_process.RenderWireError, TypeError, ValueError):
            return False
        self.commands.append(deepcopy(admitted))
        return True

    def cancel(self):
        self.cancelled = True


@pytest.fixture
def proxy_fixture():
    app = QApplication.instance() or QApplication([])
    proxies = []

    def create(*, active=True):
        process, lease = Process(), object()
        proxy = NativeAvatarProxy(lease, process_factory=lambda *_args, **_kwargs: process)
        proxies.append(proxy)
        checked, failed, released = [], [], []
        proxy.display_checked.connect(lambda identity, value: checked.append((identity, value)))
        proxy.failed.connect(failed.append)
        proxy.lease_released.connect(released.append)
        if active:
            process.emit(render_process.RendererEvent("ready", {
                "report": report(1, visible=False), "expressions": []}))
            proxy._poll()
            assert proxy.activate()
            process.emit(render_process.RendererEvent("activated", {
                "id": process.commands[-1]["id"], "before_frame": 1, "report": report(2)}))
            proxy._poll()
            assert proxy.isVisible()
        return proxy, process, lease, checked, failed, released

    yield create
    for proxy in proxies:
        proxy.timer.stop()
    assert app is not None


def test_one_owned_display_diagnostic_is_published_only_after_a_later_frame(proxy_fixture):
    proxy, process, _, checked, failed, _ = proxy_fixture()
    identity = proxy.probe_display(GEOMETRY)
    assert identity and proxy.probe_display(GEOMETRY) is None
    event = ack(identity)
    process.emit(event)
    proxy._poll()
    assert checked == [(identity, evidence())] and not failed
    event.payload["evidence"]["crop_size"][0] = 9999
    assert checked[0][1]["crop_size"] == [320, 480]
    assert proxy.probe_display(GEOMETRY) is not None


def test_unowned_ack_does_not_replace_current_frames_or_geometry(proxy_fixture):
    proxy, process, _, checked, failed, _ = proxy_fixture()
    before = proxy.report()
    identity = proxy.probe_display(GEOMETRY)
    process.emit(ack("not-owned", frames=500, geometry=[-1000, -1000, 640, 640]))
    proxy._poll()
    assert proxy.report() == before and not checked and not failed
    process.emit(ack(identity))
    proxy._poll()
    assert len(checked) == 1


def test_duplicate_old_ack_cannot_poison_the_next_diagnostic_baseline(proxy_fixture):
    proxy, process, _, checked, failed, _ = proxy_fixture()
    identity = proxy.probe_display(GEOMETRY)
    process.emit(ack(identity))
    proxy._poll()
    before = proxy.report()
    process.emit(ack(identity, frames=500))
    proxy._poll()
    assert proxy.report() == before
    replacement = proxy.probe_display(GEOMETRY)
    process.emit(ack(replacement, frames=4))
    proxy._poll()
    assert [item[0] for item in checked] == [identity, replacement] and not failed


@pytest.mark.parametrize("change", ["stale_frame", "different_geometry"])
def test_owned_ack_without_matching_geometry_and_advancing_frame_fails_protocol(
        proxy_fixture, change):
    proxy, process, _, checked, failed, _ = proxy_fixture()
    identity = proxy.probe_display(GEOMETRY)
    event = ack(identity, frames=2 if change == "stale_frame" else 3)
    if change == "different_geometry":
        event.payload["evidence"]["geometry"][:2] = [30, 40]
    process.emit(event)
    proxy._poll()
    assert not checked and failed == ["renderer_protocol"] and process.cancelled
    assert not proxy._display_commands and proxy.probe_display(GEOMETRY) is None


@pytest.mark.parametrize("key", ["error_type", "resource_cleanup_error_type"])
def test_owned_ack_native_error_cannot_publish_successful_display_evidence(proxy_fixture, key):
    proxy, process, _, checked, failed, _ = proxy_fixture()
    identity = proxy.probe_display(GEOMETRY)
    event = ack(identity)
    event.payload["report"][key] = "NativeFailure"
    process.emit(event)
    proxy._poll()
    assert not checked and failed == ["renderer_protocol"] and process.cancelled


@pytest.mark.parametrize("closed", [False, True])
@pytest.mark.parametrize("terminal_first", [False, True])
def test_terminal_event_wins_over_queued_capture_ack_and_retains_live_owner(
        proxy_fixture, closed, terminal_first):
    proxy, process, lease, checked, failed, released = proxy_fixture()
    identity = proxy.probe_display(GEOMETRY)
    terminal = (render_process.RendererEvent("closed", {
        "window_closed": True, "sdk_owner_released": True,
        "snapshot_pins_released": True, "cleanup_error_type": None}) if closed else
        render_process.RendererEvent("failed", {"code": "worker_crash"}))
    capture_ack = ack(identity)
    process.emit(*( (terminal, capture_ack) if terminal_first else (capture_ack, terminal)))
    proxy._poll()
    assert not checked and not released and proxy._owns_sdk
    assert failed == ([] if closed else ["worker_crash"])
    process.stopped = True
    proxy._poll()
    assert released == [lease] and not proxy._owns_sdk


def test_close_and_cancel_retire_owned_diagnostic_before_late_ack(proxy_fixture):
    proxy, process, _, checked, failed, _ = proxy_fixture()
    identity = proxy.probe_display(GEOMETRY)
    proxy.close()
    assert not proxy._display_commands and proxy.probe_display(GEOMETRY) is None
    process.emit(ack(identity))
    proxy._poll()
    assert not checked and not failed


def test_failed_command_send_leaves_no_outstanding_diagnostic_and_allows_explicit_retry(
        proxy_fixture):
    proxy, process, _, checked, failed, _ = proxy_fixture()
    process.send_allowed = False
    assert proxy.probe_display(GEOMETRY) is None and not proxy._display_commands
    process.send_allowed = True
    identity = proxy.probe_display(GEOMETRY)
    process.emit(ack(identity))
    proxy._poll()
    assert len(checked) == 1 and not failed


def test_command_and_pending_geometry_use_the_same_owned_snapshot(proxy_fixture):
    proxy, process, _, checked, failed, _ = proxy_fixture()
    caller_geometry = list(GEOMETRY)
    send = process.send

    def mutate_after_admission(command):
        admitted = send(command)
        caller_geometry[:2] = [999, 999]
        return admitted

    process.send = mutate_after_admission
    identity = proxy.probe_display(caller_geometry)
    assert process.commands[-1]["geometry"] == GEOMETRY
    assert proxy._display_commands[identity][0] == GEOMETRY
    process.emit(ack(identity))
    proxy._poll()
    assert len(checked) == 1 and not failed


def test_hidden_unready_stopped_or_rejected_commands_cannot_begin_capture(proxy_fixture):
    proxy, process, _, _, _, _ = proxy_fixture(active=False)
    assert proxy.probe_display(GEOMETRY) is None
    proxy.render_ready = True
    assert proxy.probe_display(GEOMETRY) is None
    proxy._shown = True
    assert proxy.probe_display([10, 20, 0, 620]) is None
    assert not proxy._display_commands
    process.stopped = True
    assert proxy.probe_display(GEOMETRY) is None


def queue_only_process():
    """Exercise real send/poll admission without starting a worker or thread."""
    value = object.__new__(render_process.RendererProcess)
    value.cancelled = threading.Event()
    value._finished = False
    value._lock = threading.Lock()
    value._commands, value._events = deque(), deque()
    value._latest = {}
    value._terminal_code = None
    value._terminal_observed = False
    value._sequence = 0
    return value


def test_transport_cancellation_rejects_new_probe_and_fences_queued_ack():
    process = queue_only_process()
    command = {"kind": "probe_display", "id": "owned-1", "geometry": GEOMETRY}
    assert process.send(command)
    assert list(process._commands) == [command]
    process._events.extend((ack("owned-1"), render_process.RendererEvent("failed", {
        "code": "cancelled"})))
    process.cancelled.set()
    assert not process.send({**command, "id": "owned-2"})
    assert [event.kind for event in process.poll()] == ["failed"]


def test_transport_bounded_or_invalid_queue_admission_retains_no_display_request():
    process = queue_only_process()
    command = {"kind": "probe_display", "id": "owned-1", "geometry": GEOMETRY}
    assert not process.send({**command, "geometry": [0, 0, 64, 2049]})
    assert not process._commands
    process._commands.extend([command] * render_process.MAX_CONTROL)
    assert not process.send({**command, "id": "owned-2"})
    assert len(process._commands) == render_process.MAX_CONTROL
