"""Renderer IPC/process regressions; no Qt application, GPU or model decoding."""

import base64
from functools import partial
import json
import os
import socket
import struct
import sys
import threading
import time
from types import SimpleNamespace
import zlib

import pytest

from amika.avatar import render_process as implementation
from amika.avatar.model import ModelDescriptor, ModelValidationError
from amika.avatar.snapshot import SnapshotLease


def png(width=16, height=8, *, overflow=False):
    def chunk(kind, value):
        return (struct.pack("!I", len(value)) + kind + value
                + struct.pack("!I", zlib.crc32(kind + value)))

    rows = b"".join(b"\x00" + b"\x00\x00\x00\x00" * (width // 2)
                    + b"\xff\xff\xff\xff" * (width - width // 2) for _ in range(height))
    if overflow:
        rows += b"extra inflated pixels"
    raw = (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack("!IIBBBBB", width, height, 8, 6, 0, 0, 0))
           + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b""))
    return base64.b64encode(raw).decode("ascii")


def report(frames=2, *, visible=False):
    return {"frames": frames, "total_frames": frames, "error_type": None,
        "resource_cleanup_error_type": None, "renderer_hidden": not visible,
        "renderer_visible": visible, "logical_size": [420, 620], "logical_position": [10, 20],
        "alpha_samples": {"zero": 1, "opaque": 1, "partial": 0}}


def emit(channel, token, kind, payload):
    implementation._send_packet(channel, {"token": token, "kind": kind, "payload": payload})


def closed(channel, token, *, cleanup_error=None):
    emit(channel, token, "closed", {"window_closed": True, "sdk_owner_released": True,
        "snapshot_pins_released": True, "cleanup_error_type": cleanup_error})
    channel.shutdown(socket.SHUT_WR)


def interactive_renderer(channel, token):
    try:
        launch = implementation._receive_packet(channel, limit=implementation.MAX_REQUEST)
        selection, _ = implementation._launch(launch, token)
        ready_report = report()
        if selection.get("graphics") == "software":
            ready_report["graphics_mode"] = "software"
        emit(channel, token, "ready", {"report": ready_report, "expressions": ["smile"], "png": png()})
        active = False
        while True:
            message = implementation._receive_packet(channel, timeout=5)
            command = message["command"]
            kind, identity = command["kind"], command["id"]
            if kind == "activate":
                active = True
                emit(channel, token, "activated", {"id": identity, "before_frame": 2,
                    "report": report(3, visible=True)})
            elif kind == "expression":
                emit(channel, token, "expression_ack", {"id": identity,
                    "accepted": command["expression"] == "smile"})
            elif kind == "playback":
                emit(channel, token, "playback_ack", {"id": identity, "accepted": True,
                    "sequence": command["event"]["sequence"]})
            elif kind == "snapshot":
                emit(channel, token, "snapshot", {"id": identity, "report": report(4, visible=active),
                                                   "png": png()})
            elif kind == "presentation":
                emit(channel, token, "presentation_ack", {"id": identity,
                    **{field: command[field] for field in implementation.PRESENTATION_FIELDS}})
            elif kind == "caption":
                emit(channel, token, "caption_ack", {"id": identity})
            elif kind == "close":
                closed(channel, token)
                return
    finally:
        channel.close()


def neutral_command_renderer(channel, token):
    """Echo only admitted canonical clear commands through an owned fixture."""
    try:
        launch = implementation._receive_packet(channel, limit=implementation.MAX_REQUEST)
        value = report()
        value.update(renderer_backend="native-core", model_generation=launch["model_session"])
        emit(channel, token, "ready", {"report": value, "expressions": [], "png": png()})
        while True:
            command = implementation._receive_packet(channel)["command"]
            if command["kind"] == "expression":
                emit(channel, token, "expression_ack", {"id": command["id"],
                    "accepted": command["expression"] == "neutral"})
            elif command["kind"] == "close":
                closed(channel, token)
                return
    finally:
        channel.close()


def crashing_renderer(channel, token):
    implementation._receive_packet(channel, limit=implementation.MAX_REQUEST)
    os._exit(19)


def stalled_renderer(channel, token):
    implementation._receive_packet(channel, limit=implementation.MAX_REQUEST)
    time.sleep(10)


def stale_activation_renderer(channel, token):
    implementation._receive_packet(channel, limit=implementation.MAX_REQUEST)
    emit(channel, token, "ready", {"report": report(), "expressions": [], "png": png()})
    message = implementation._receive_packet(channel)
    emit(channel, token, "activated", {"id": message["command"]["id"], "before_frame": 2,
                                       "report": report(2, visible=True)})
    time.sleep(10)


def unmatched_activation_renderer(channel, token):
    implementation._receive_packet(channel, limit=implementation.MAX_REQUEST)
    emit(channel, token, "ready", {"report": report(), "expressions": [], "png": png()})
    implementation._receive_packet(channel)
    emit(channel, token, "activated", {"id": "different-session", "before_frame": 2,
                                       "report": report(3, visible=True)})
    time.sleep(10)


def cleanup_failure_renderer(channel, token):
    implementation._receive_packet(channel, limit=implementation.MAX_REQUEST)
    emit(channel, token, "ready", {"report": report(), "expressions": [], "png": png()})
    implementation._receive_packet(channel)
    closed(channel, token, cleanup_error="NativeCleanupError")
    channel.close()


def heartbeat_stall_renderer(channel, token):
    implementation._receive_packet(channel, limit=implementation.MAX_REQUEST)
    emit(channel, token, "ready", {"report": report(), "expressions": [], "png": png()})
    time.sleep(10)


def reported_failure_renderer(channel, token):
    implementation._receive_packet(channel, limit=implementation.MAX_REQUEST)
    emit(channel, token, "failed", {"code": "native_render_failed"})
    closed(channel, token)
    channel.close()


def memory_failure_renderer(channel, token):
    implementation._receive_packet(channel, limit=implementation.MAX_REQUEST)
    emit(channel, token, "failed", {"code": "memory_exhausted"})
    closed(channel, token)
    channel.close()


def failure_without_close_renderer(channel, token):
    implementation._receive_packet(channel, limit=implementation.MAX_REQUEST)
    emit(channel, token, "failed", {"code": "native_render_failed"})
    time.sleep(10)


def native_interactive_renderer(channel, token):
    """Owned child fixture; validates transport without loading any SDK."""
    try:
        launch = implementation._receive_packet(channel, limit=implementation.MAX_REQUEST)
        selection, session = implementation._launch(launch, token)
        assert selection["backend"] == "native-core"
        value = report()
        value.update(renderer_backend="native-core", model_generation=session)
        emit(channel, token, "ready", {"report": value, "expressions": [], "png": png()})
        while True:
            message = implementation._receive_packet(channel, timeout=5)
            command = message["command"]
            if command["kind"] == "playback":
                assert command["event"]["model_session"] == session
                emit(channel, token, "playback_ack", {"id": command["id"],
                    "accepted": True, "sequence": command["event"]["sequence"]})
            elif command["kind"] == "configure":
                emit(channel, token, "configure_ack", {"id": command["id"], "accepted": True})
            elif command["kind"] == "close":
                closed(channel, token)
                return
    finally:
        channel.close()


def animation_payload(sequence=1, *, frame=4, session=7):
    return {"model_session": session, "frame_generation": frame, "sequence": sequence,
        "events": [{"kind": "user", "track": "action", "generation": 1, "time": .25,
                    "value": "opaque:C:/model/event", "reason": None}]}


def native_motion_renderer(channel, token, *, mode="fifo"):
    """Spawned protocol fixture; never opens a model, window, or native library."""
    try:
        launch = implementation._receive_packet(channel, limit=implementation.MAX_REQUEST)
        _, session = implementation._launch(launch, token)
        value = report() | {"renderer_backend": "native-core", "model_generation": session,
                            "motion_groups": {"Probe": 1}}
        emit(channel, token, "ready", {"report": value, "expressions": [], "png": png()})
        if mode == "preactivation":
            emit(channel, token, "animation_events", animation_payload(session=session))
        generation = 0
        while True:
            command = implementation._receive_packet(channel, timeout=5)["command"]
            kind, identity = command["kind"], command["id"]
            if kind == "activate":
                emit(channel, token, "activated", {"id": identity, "before_frame": 2,
                    "report": value | report(3, visible=True)})
            elif kind == "motion_start":
                generation += 1
                ack = {"id": identity, "accepted": True, "model_session": session,
                       "track": command["track"], "generation": generation}
                if mode == "wrong-session":
                    ack["model_session"] += 1
                elif mode == "wrong-track":
                    ack["track"] = "idle"
                elif mode == "replay":
                    ack["generation"] = 1
                emit(channel, token, "motion_start_ack", ack)
                if mode in ("fifo", "gap", "terminal"):
                    emit(channel, token, "animation_events", animation_payload(session=session))
                    emit(channel, token, "animation_events", animation_payload(
                        3 if mode == "gap" else 2, frame=5, session=session))
                if mode == "terminal":
                    emit(channel, token, "closed", {"window_closed": True, "sdk_owner_released": True,
                        "snapshot_pins_released": True, "cleanup_error_type": None})
                    # Parent must fence queued motion events before exit proves cleanup.
                    time.sleep(.75)
                    channel.shutdown(socket.SHUT_WR)
                    return
            elif kind == "motion_cancel":
                emit(channel, token, "motion_cancel_ack", {"id": identity, "accepted": True,
                    "model_session": session, "track": command["track"],
                    "generation": command["generation"] + (mode == "wrong-cancel")})
            elif kind == "close":
                closed(channel, token)
                return
    finally:
        channel.close()


def motion_start_command(identity="start-1", *, session=7):
    return {"kind": "motion_start", "id": identity, "model_session": session,
        "group": "Probe", "index": 0, "track": "action", "loop": None, "weight": 1.}


def native_wrong_backend_renderer(channel, token):
    implementation._receive_packet(channel, limit=implementation.MAX_REQUEST)
    emit(channel, token, "ready", {"report": report(), "expressions": [], "png": png()})
    time.sleep(10)


def native_wrong_session_renderer(channel, token):
    launch = implementation._receive_packet(channel, limit=implementation.MAX_REQUEST)
    value = report()
    value.update(renderer_backend="native-core", model_generation=launch["model_session"] + 1)
    emit(channel, token, "ready", {"report": value, "expressions": [], "png": png()})
    time.sleep(10)


def native_wrong_sequence_renderer(channel, token):
    launch = implementation._receive_packet(channel, limit=implementation.MAX_REQUEST)
    value = report()
    value.update(renderer_backend="native-core", model_generation=launch["model_session"])
    emit(channel, token, "ready", {"report": value, "expressions": [], "png": png()})
    command = implementation._receive_packet(channel)["command"]
    emit(channel, token, "playback_ack", {"id": command["id"], "accepted": True,
        "sequence": command["event"]["sequence"] + 1})
    time.sleep(10)


def native_unmatched_ack_renderer(channel, token):
    launch = implementation._receive_packet(channel, limit=implementation.MAX_REQUEST)
    value = report()
    value.update(renderer_backend="native-core", model_generation=launch["model_session"])
    emit(channel, token, "ready", {"report": value, "expressions": [], "png": png()})
    implementation._receive_packet(channel)
    emit(channel, token, "configure_ack", {"id": "foreign-command", "accepted": True})
    time.sleep(10)


def native_unacknowledged_control_renderer(channel, token):
    launch = implementation._receive_packet(channel, limit=implementation.MAX_REQUEST)
    value = report()
    value.update(renderer_backend="native-core", model_generation=launch["model_session"])
    emit(channel, token, "ready", {"report": value, "expressions": [], "png": png()})
    implementation._receive_packet(channel)
    # Live reports cannot substitute for the ordered control acknowledgment.
    for _ in range(100):
        emit(channel, token, "report", {"report": value})
        time.sleep(.02)


@pytest.fixture
def lease(tmp_path):
    root = tmp_path / "cache"
    directory = root / ("amika-avatar-" + "a" * 32)
    path = directory / "snapshot.model3.json"
    moc = directory / "asset-0000.moc3"
    descriptor = ModelDescriptor(path, (moc,), (), (), (), (), model_json=json.dumps({
        "Version": 3, "FileReferences": {"Moc": moc.name, "Textures": []}}))
    return SnapshotLease(descriptor, (), directory, root,
        known_files=(moc.name, path.name, "manifest.json"), manifest_json='{"version":1}')


@pytest.fixture
def renderer(lease):
    workers = []

    def create(target=interactive_renderer, timeout=2.0, **options):
        value = implementation.RendererProcess(lease, timeout=timeout, worker_target=target, **options)
        workers.append(value)
        return value

    yield create
    for value in workers:
        value.cancel()
        assert value.close(timeout=2)


@pytest.fixture
def native_selection(tmp_path):
    return {"backend": "native-core", "core_dll": str(tmp_path / "explicit.dll"),
        "core_sha256": "d" * 64, "shader_dir": str(tmp_path / "shaders"),
        "bank_directory": None, "bank": None,
        "framing": {"profile": "witch", "show_wings": True, "body_mode": "full"}}


def playback_wire(sequence=1, session=7):
    from amika.audio.clock import PlaybackClock
    from amika.avatar.playback_events import event_to_wire, playback_event
    clock = PlaybackClock()
    identity = clock.begin("turn", "speech", "segment", sample_rate=1000,
        voice_frames=1000, pause_before_ms=0, pause_after_ms=0)
    return event_to_wire(playback_event("begin", clock, identity, sequence=sequence,
        model_session=session, cue={"emotion": "senang", "stage": "surface", "partId": "one",
            "rhythm": {"step": .02, "envelope": [.5] * 50, "events": []}}))


def test_native_launch_selection_and_ordered_consumed_pcm_controls(renderer, native_selection):
    value = renderer(native_interactive_renderer, renderer_selection=native_selection, model_session=7)
    native_selection["framing"]["body_mode"] = "half"
    ready, _ = wait_for(value, "ready")
    assert ready.payload["report"]["renderer_backend"] == "native-core"
    assert ready.payload["report"]["model_generation"] == 7
    assert value.renderer_selection["framing"]["body_mode"] == "full"
    event = playback_wire()
    assert value.send({"kind": "playback", "id": "begin-1", "event": event})
    event["sequence"] = 999
    ack, _ = wait_for(value, "playback_ack")
    assert ack.payload == {"id": "begin-1", "accepted": True, "sequence": 1}
    assert value.send({"kind": "configure", "id": "framing-1", "options": {"body_mode": "half"}})
    configured, _ = wait_for(value, "configure_ack")
    assert configured.payload == {"id": "framing-1", "accepted": True}


@pytest.mark.parametrize("selection", [None, "neutral", "netral"])
def test_explicit_clear_wire_command_is_canonical_and_preserves_request_identity(selection):
    command = {"kind": "expression", "id": "clear-1", "expression": selection}
    assert implementation._command(command) == {
        "kind": "expression", "id": "clear-1", "expression": "neutral"}
    assert command["expression"] is selection


@pytest.mark.parametrize("selection", [True, {}, [], "", "bad\0name", "\ud800", "x" * 257])
def test_malformed_expression_wire_data_never_becomes_a_clear(selection):
    with pytest.raises(implementation.RenderWireError):
        implementation._command({"kind": "expression", "id": "clear-1", "expression": selection})


def test_missing_expression_field_cannot_be_treated_as_explicit_null():
    with pytest.raises(implementation.RenderWireError):
        implementation._command({"kind": "expression", "id": "clear-1"})


def test_neutral_aliases_cross_owned_renderer_transport_with_canonical_ack(renderer, native_selection):
    value = renderer(neutral_command_renderer, renderer_selection=native_selection, model_session=7)
    ready, _ = wait_for(value, "ready")
    assert ready.payload["expressions"] == []
    for number, selection in enumerate((None, "neutral", "netral")):
        identity = f"clear-{number}"
        assert value.send({"kind": "expression", "id": identity, "expression": selection})
        ack, _ = wait_for(value, "expression_ack")
        assert ack.payload == {"id": identity, "accepted": True}
    assert value.close(timeout=2) and value.stopped


@pytest.mark.parametrize("target", [native_wrong_backend_renderer, native_wrong_session_renderer])
def test_native_candidate_cannot_claim_another_backend_or_model_session(renderer, native_selection, target):
    value = renderer(target, renderer_selection=native_selection, model_session=7)
    failed, events = wait_for(value, "failed")
    assert failed.payload["code"] == "worker_protocol"
    assert not any(event.kind == "ready" for event in events)


def test_playback_ack_sequence_must_match_the_owned_command(renderer, native_selection):
    value = renderer(native_wrong_sequence_renderer, renderer_selection=native_selection, model_session=7)
    wait_for(value, "ready")
    assert value.send({"kind": "playback", "id": "begin-1", "event": playback_wire()})
    failed, events = wait_for(value, "failed")
    assert failed.payload["code"] == "worker_protocol"
    assert not any(event.kind == "playback_ack" for event in events)


def test_configuration_ack_must_match_an_owned_pending_command(renderer, native_selection):
    value = renderer(native_unmatched_ack_renderer, renderer_selection=native_selection, model_session=7)
    wait_for(value, "ready")
    assert value.send({"kind": "configure", "id": "framing-1", "options": {"show_wings": False}})
    failed, events = wait_for(value, "failed")
    assert failed.payload["code"] == "worker_protocol"
    assert not any(event.kind == "configure_ack" for event in events)


def test_native_control_ack_deadline_holds_while_renderer_heartbeats_continue(renderer, native_selection):
    value = renderer(native_unacknowledged_control_renderer, timeout=1.,
        renderer_selection=native_selection, model_session=7)
    wait_for(value, "ready")
    assert value.send({"kind": "configure", "id": "framing-1", "options": {"show_wings": False}})
    failed, events = wait_for(value, "failed")
    assert failed.payload["code"] == "timeout"
    assert not any(event.kind == "configure_ack" for event in events)


def test_stale_model_playback_cannot_enter_new_renderer_queue(renderer, native_selection):
    value = renderer(native_interactive_renderer, renderer_selection=native_selection, model_session=7)
    wait_for(value, "ready")
    assert not value.send({"kind": "playback", "id": "old-model", "event": playback_wire(session=6)})
    assert not value.stopped and not value.cancelled.is_set()
    assert value.send({"kind": "playback", "id": "current-model", "event": playback_wire()})
    ack, _ = wait_for(value, "playback_ack")
    assert ack.payload["id"] == "current-model"


@pytest.mark.parametrize("selection", [{"backend": "legacy"}, {"backend": "legacy", "graphics": "software"}])
def test_legacy_renderer_admits_only_current_session_playback_and_blocks_core_controls(renderer, selection):
    value = renderer(renderer_selection=selection, model_session=7)
    wait_for(value, "ready")
    assert not value.send({"kind": "playback", "event": playback_wire(session=6)})
    assert not value.send({"kind": "configure", "options": {"body_mode": "half"}})
    assert not value.send(motion_start_command("core-only"))
    assert value.send({"kind": "playback", "id": "current-model", "event": playback_wire()})
    ack, _ = wait_for(value, "playback_ack")
    assert ack.payload == {"id": "current-model", "accepted": True, "sequence": 1}
    assert not value.cancelled.is_set()


def test_short_controller_lock_contention_does_not_drop_playback():
    held = threading.Lock()
    attempted = threading.Event()

    class ObservedLock:
        def acquire(self, blocking=True):
            if not blocking:
                acquired = held.acquire(blocking=False)
                attempted.set()
                return acquired
            attempted.set()
            return held.acquire()

        def release(self):
            held.release()

        def __enter__(self):
            self.acquire()

        def __exit__(self, *_):
            self.release()

    value = implementation.RendererProcess.__new__(implementation.RendererProcess)
    value.cancelled = threading.Event()
    value._finished = value._terminal_observed = False
    value._commands, value._sequence = implementation.deque(), 0
    value._lock = ObservedLock()
    value.model_session = 7
    results = []
    command = {"kind": "playback", "id": "begin", "event": playback_wire()}
    sender = threading.Thread(target=lambda: results.append(value.send(command)))
    with held:
        sender.start()
        assert attempted.wait(2)
    sender.join(2)
    assert results == [True]
    assert list(value._commands) == [command]


@pytest.mark.parametrize("options", [{}, {"profile": "witch"}, {"show_wings": 1},
    {"body_mode": "head"}, {"config": {}}, {"show_wings": True, "extra": False}])
def test_runtime_framing_control_exact_admission(options):
    with pytest.raises(implementation.RenderWireError):
        implementation._command({"kind": "configure", "id": "control", "options": options})


@pytest.mark.parametrize("changed", [{"accepted": 1}, {"sequence": True}, {"sequence": 0},
    {"sequence": 0x80000000}, {"extra": None}])
def test_playback_ack_exact_envelope_admission(changed):
    payload = {"id": "begin-1", "accepted": True, "sequence": 1} | changed
    with pytest.raises(implementation.RenderWireError):
        implementation._event({"token": "owner", "kind": "playback_ack", "payload": payload}, "owner")


def test_unprepared_bank_selection_cannot_launch_native_child(native_selection):
    native_selection["bank_directory"] = native_selection["shader_dir"]
    with pytest.raises(implementation.RenderWireError) as error:
        implementation._launch({"token": "owner", "kind": "launch", "lease": {},
            "prototype_motion": False, "renderer_selection": native_selection, "model_session": 1}, "owner")
    assert error.value.code == "invalid_snapshot"


@pytest.mark.parametrize("session", [True, 0, -1, 0x80000000, 1.0])
def test_native_launch_session_admission_before_process_creation(lease, native_selection, session):
    with pytest.raises(ValueError):
        implementation.RendererProcess(lease, renderer_selection=native_selection, model_session=session)


@pytest.mark.parametrize("alter", ["missing-session", "extra", "partial-selection", "bool-session"])
def test_exact_native_launch_packet_admission(native_selection, alter):
    launch = {"token": "owner", "kind": "launch", "lease": {}, "prototype_motion": False,
        "renderer_selection": native_selection, "model_session": 1}
    if alter == "missing-session":
        launch.pop("model_session")
    elif alter == "extra":
        launch["extra"] = None
    elif alter == "partial-selection":
        launch["renderer_selection"] = {"backend": "native-core"}
    else:
        launch["model_session"] = True
    with pytest.raises(implementation.RenderWireError):
        implementation._launch(launch, "owner")


@pytest.mark.parametrize("changed", [{"playback_event_count": True}, {"authored_evaluations": -1},
    {"rest_pose_evaluations": True}, {"rest_pose_evaluations": -1},
    {"unique_rendered_frames": True}, {"unique_rendered_fps": -1}, {"render_elapsed_seconds": True},
    {"device_playback_coupled": 1}, {"renderer_backend": "unknown"},
    {"playback_sample": {"speaking": True, "voice_position": 1., "mouth_level": 2.}},
    {"playback_sample": {"speaking": True, "voice_position": 1., "mouth_level": .5, "extra": 0}}])
def test_core_report_rejects_invalid_evidence(changed):
    value = report() | changed
    with pytest.raises(implementation.RenderWireError):
        implementation._report(value)


def test_core_framing_evidence_survives_report_admission():
    value = report() | {"native_framing": {"preset": "with-wings", "show_wings": True,
        "body_mode": "half", "wing_parameter_available": False, "hidden_part_count": 3,
        "rest_bounds": {"minX": -1., "maxX": 1., "minY": -2., "maxY": 2.}}}
    assert implementation._report(value)["native_framing"] == value["native_framing"]


def test_spawned_motion_ack_and_painted_batches_preserve_fifo(renderer, native_selection):
    value = renderer(native_motion_renderer, renderer_selection=native_selection, model_session=7)
    wait_for(value, "ready")
    assert value.send({"kind": "activate", "id": "activate-1"})
    wait_for(value, "activated")
    assert value.send(motion_start_command())
    batches, events = [], []
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline and len(batches) < 2:
        values = value.poll()
        events.extend(values)
        batches.extend(item for item in values if item.kind == "animation_events")
        time.sleep(.005)
    assert [item.kind for item in events] == ["motion_start_ack", "animation_events", "animation_events"]
    assert [item.payload["sequence"] for item in batches] == [1, 2]
    assert value.send({"kind": "motion_cancel", "id": "cancel-1", "model_session": 7,
        "track": "action", "generation": 1, "fade_out": .25})
    ack, _ = wait_for(value, "motion_cancel_ack")
    assert ack.payload == {"id": "cancel-1", "accepted": True, "model_session": 7,
                           "track": "action", "generation": 1}


@pytest.mark.parametrize("mode", ["wrong-session", "wrong-track", "gap", "wrong-cancel", "replay"])
def test_spawned_motion_protocol_fences_mismatch_gap_and_replay(renderer, native_selection, mode):
    value = renderer(partial(native_motion_renderer, mode=mode),
        renderer_selection=native_selection, model_session=7)
    wait_for(value, "ready")
    assert value.send({"kind": "activate", "id": "activate-1"})
    wait_for(value, "activated")
    assert value.send(motion_start_command())
    if mode in ("wrong-cancel", "replay"):
        wait_for(value, "motion_start_ack")
        assert value.send({"kind": "motion_cancel", "id": "cancel-1", "model_session": 7,
            "track": "action", "generation": 1, "fade_out": 0} if mode == "wrong-cancel"
            else motion_start_command("start-2"))
    failed, events = wait_for(value, "failed")
    assert failed.payload["code"] == "worker_protocol"
    if mode != "gap":
        assert not any(item.kind in ("motion_start_ack", "motion_cancel_ack") for item in events)
    else:
        assert not any(item.kind == "animation_events" and item.payload["sequence"] == 3
                       for item in events)


def test_spawned_animation_before_activation_is_protocol_failure(renderer, native_selection):
    value = renderer(partial(native_motion_renderer, mode="preactivation"),
        renderer_selection=native_selection, model_session=7)
    failed, events = wait_for(value, "failed")
    assert failed.payload["code"] == "worker_protocol"
    assert not any(item.kind == "animation_events" for item in events)


def test_observed_child_close_fences_events_while_process_still_owns_resources(renderer, native_selection):
    value = renderer(partial(native_motion_renderer, mode="terminal"),
        renderer_selection=native_selection, model_session=7)
    wait_for(value, "ready")
    assert value.send({"kind": "activate", "id": "activate-1"})
    wait_for(value, "activated")
    assert value.send(motion_start_command())
    deadline = time.monotonic() + 3
    while not value._terminal_observed and time.monotonic() < deadline:
        time.sleep(.005)
    assert value._terminal_observed and not value.stopped
    assert not value.send(motion_start_command("late-start"))
    assert not value.send({"kind": "configure", "id": "late-configure", "options": {"body_mode": "half"}})
    assert not value.send({"kind": "playback", "id": "late-playback", "event": playback_wire()})
    assert not any(item.kind in ("motion_start_ack", "motion_cancel_ack", "animation_events")
                   for item in value.poll())
    ended, _ = wait_for(value, "closed")
    assert ended.payload["sdk_owner_released"] is True


def test_motion_commands_cannot_enter_foreign_model_or_legacy_queue(renderer, native_selection):
    native = renderer(native_motion_renderer, renderer_selection=native_selection, model_session=7)
    wait_for(native, "ready")
    assert not native.send(motion_start_command(session=6))
    legacy = renderer()
    wait_for(legacy, "ready")
    assert not legacy.send(motion_start_command())
    assert not native.cancelled.is_set() and not legacy.cancelled.is_set()


@pytest.mark.parametrize("kind, payload", [("motion_start_ack", {"id": "a", "accepted": True,
    "model_session": 7, "track": "action", "generation": True}),
    ("animation_events", animation_payload() | {"events": []})])
def test_motion_packets_use_exact_bounded_admission(kind, payload):
    with pytest.raises(implementation.RenderWireError):
        implementation._event({"token": "owner", "kind": kind, "payload": payload}, "owner")


def test_ordered_parent_queue_overflow_retains_terminal_proof_slots():
    value = implementation.RendererProcess.__new__(implementation.RendererProcess)
    value.cancelled = threading.Event()
    value._lock = threading.Lock()
    value._events, value._latest = implementation.deque(), {}
    value._terminal_code = None
    for sequence in range(1, implementation.MAX_CONTROL + 1):
        value._publish(implementation.RendererEvent("animation_events", animation_payload(sequence)))
    with pytest.raises(implementation.RenderWireError) as error:
        value._publish(implementation.RendererEvent("animation_events", animation_payload(17)))
    assert error.value.code == "queue_full"
    value._publish(implementation.RendererEvent("failed", {"code": "queue_full"}))
    value._publish(implementation.RendererEvent("closed", {"window_closed": True}))
    assert len(value._events) == implementation.MAX_CONTROL + 2
    assert [item.kind for item in value.poll()] == ["failed", "closed"]


def test_ordered_child_queue_overflow_records_failure_without_coalescing_motion():
    transport = implementation._ChildTransport.__new__(implementation._ChildTransport)
    transport.token = "owner"
    transport.lock = threading.Lock()
    transport.controls, transport.latest = implementation.deque(), {}
    transport.error_code = "worker_protocol"
    transport.failed = threading.Event()
    for sequence in range(1, implementation.MAX_CONTROL + 1):
        transport.emit("animation_events", animation_payload(sequence))
    transport.emit("animation_events", animation_payload(17))
    assert transport.failed.is_set() and transport.error_code == "queue_full"
    assert [item["payload"]["sequence"] for item in transport.controls] == list(range(1, 17))
    transport.emit("failed", {"code": "queue_full"})
    transport.emit("closed", {"window_closed": True})
    assert len(transport.controls) == implementation.MAX_CONTROL + 2 and not transport.latest


@pytest.mark.parametrize("changed", [{"motion_event_count": True}, {"motion_event_count": -1},
    {"motion_callback_error_count": 0x80000000}, {"virtual_parameter_count": 1.0},
    {"virtual_part_count": -1}, {"part_count": True}, {"part_count": -1}, {"part_count": 16385},
    {"virtual_state_sample": {"parameters": {}, "parts": {"a": True}}}])
def test_animation_report_rejects_false_unbounded_or_nonfinite_evidence(changed):
    with pytest.raises(implementation.RenderWireError):
        implementation._report(report() | changed)


def test_virtual_sample_opaque_ids_and_motion_counters_survive_report_admission():
    additions = {"motion_event_count": 3, "motion_callback_error_count": 0, "part_count": 220,
        "virtual_parameter_count": 2, "virtual_part_count": 1,
        "virtual_state_sample": {"parameters": {"Virtual/a": .25}, "parts": {"Part:b": .5}}}
    value = implementation._report(report() | additions)
    assert all(value[key] == data for key, data in additions.items())


@pytest.mark.parametrize("character", ["\u7b11", "\U0001f600"])
def test_complete_animation_envelope_uses_utf8_and_respects_wire_budget(character):
    from amika.avatar.animation_events import MAX_BATCH_BYTES, animation_batch
    payload = animation_payload()
    payload["events"][0]["value"] = character * ((60 * 1024) // len(character.encode("utf-8")))
    packet = {"token": "a" * 32, "kind": "animation_events", "payload": animation_batch(payload)}
    encoded = implementation._encode(packet)
    assert len(encoded) - 4 <= MAX_BATCH_BYTES
    assert character.encode("utf-8") in encoded and b"\\u" not in encoded
    assert implementation._event(implementation._decode(encoded[4:]), packet["token"]).payload == payload
    # Escaping the same Unicode payload would exceed the actual packet budget.
    expanded = json.dumps(packet, ensure_ascii=True, separators=(",", ":")).encode("utf-8")
    assert len(expanded) > MAX_BATCH_BYTES
    with pytest.raises(implementation.RenderWireError):
        implementation._decode(expanded)


def test_animation_envelope_rejects_payload_at_limit_that_leaves_no_token_room():
    from amika.avatar.animation_events import MAX_BATCH_BYTES, animation_batch
    payload = animation_payload()
    empty_size = len(json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
    payload["events"][0]["value"] = "x" * (MAX_BATCH_BYTES - empty_size + len("opaque:C:/model/event"))
    payload = animation_batch(payload)
    packet = {"token": "a" * 32, "kind": "animation_events", "payload": payload}
    with pytest.raises(implementation.RenderWireError):
        implementation._encode(packet)
    with pytest.raises(implementation.RenderWireError):
        implementation._event(packet, packet["token"])


@pytest.mark.parametrize("offset", [0, 5])
def test_terminal_retirement_discards_encoded_unsent_work_but_preserves_partial_frame_and_close(offset):
    stream = implementation._PacketStream()
    first = implementation._encode({"token": "owner", "command": motion_start_command()})
    second = implementation._encode({"token": "owner", "command": motion_start_command("start-2")})
    close_packet = implementation._encode({"token": "owner", "command": {"kind": "close", "id": "close"}})
    stream.outgoing.extend((first, second, close_packet))
    stream.offset = offset
    stream.retire_commands()
    assert list(stream.outgoing) == ([first, close_packet] if offset else [close_packet])
    assert stream.offset == offset


def wait_for(value, kind, *, timeout=3):
    events = []
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        events.extend(value.poll())
        matching = [event for event in events if event.kind == kind]
        if matching:
            return matching[-1], events
        time.sleep(0.005)
    pytest.fail("The deterministic renderer did not produce " + kind)


def test_candidate_ready_is_hidden_and_activation_matches_later_frame(renderer):
    value = renderer()
    ready, _ = wait_for(value, "ready")
    assert ready.payload["report"]["renderer_hidden"]
    assert not ready.payload["report"]["renderer_visible"]
    assert not value.stopped
    assert value.send({"kind": "activate", "id": "session-2", "geometry": [30, 40, 420, 620]})
    activated, _ = wait_for(value, "activated")
    assert activated.payload["id"] == "session-2"
    assert activated.payload["report"]["frames"] > activated.payload["before_frame"]
    assert activated.payload["report"]["renderer_visible"]
    assert value.close(timeout=2)
    assert value.stopped
    assert [event.kind for event in value.poll()] == ["closed"]


def test_ordered_expression_and_snapshot_acknowledgments(renderer):
    value = renderer()
    wait_for(value, "ready")
    assert value.send({"kind": "expression", "id": "speech-1", "expression": "smile"})
    ack, _ = wait_for(value, "expression_ack")
    assert ack.payload == {"id": "speech-1", "accepted": True}
    assert value.send({"kind": "snapshot", "id": "snapshot-1"})
    snapshot, _ = wait_for(value, "snapshot")
    assert snapshot.payload["id"] == "snapshot-1"
    assert implementation.validate_png(snapshot.payload["png"])


def test_spawned_presentation_uses_boolean_state_and_owned_ack(renderer):
    value = renderer()
    wait_for(value, "ready")
    assert value.send({"kind": "activate"})
    wait_for(value, "activated")
    state = {"visible": True, "click_through": True, "edit_mode": True}
    command = {"kind": "presentation", "id": "desktop-1", **state}
    assert not value.send(dict(command, visible=0))
    assert not value.send(dict(command, edit_mode='on'))
    assert not value.send(dict(command, visible=False, reset_bounds=True))
    assert value.send(command)
    event, _ = wait_for(value, "presentation_ack")
    assert event.payload == {"id": "desktop-1", **state}
    assert not value.stopped


def test_spawned_caption_accepts_bounded_text_and_clear(renderer):
    value = renderer()
    wait_for(value, 'ready')
    assert value.send({'kind': 'activate'})
    wait_for(value, 'activated')
    command = {'kind': 'caption', 'id': 'reply-1', 'text': '<b>plain</b>'}
    assert not value.send(dict(command, text='x' * 385))
    assert not value.send(dict(command, text='bad\0input'))
    assert value.send(command)
    event, _ = wait_for(value, 'caption_ack')
    assert event.payload == {'id': 'reply-1'}
    assert value.send(dict(command, id='clear-1', text=''))
    event, _ = wait_for(value, 'caption_ack')
    assert event.payload == {'id': 'clear-1'}


@pytest.mark.parametrize("target,code", [
    (crashing_renderer, "worker_crash"), (stalled_renderer, "timeout"),
])
def test_crash_or_stall_stops_owned_child_without_parent_failure(renderer, target, code):
    value = renderer(target, timeout=0.2 if target is stalled_renderer else 2)
    failed, _ = wait_for(value, "failed")
    assert failed.payload["code"] == code
    assert value.close(timeout=2)
    assert value.stopped


@pytest.mark.parametrize("target", [stale_activation_renderer, unmatched_activation_renderer])
def test_bad_activation_proof_cannot_publish_success(renderer, target):
    value = renderer(target)
    wait_for(value, "ready")
    assert value.send({"kind": "activate", "id": "session-2"})
    failed, events = wait_for(value, "failed")
    assert failed.payload["code"] == "worker_protocol"
    assert not any(event.kind == "activated" for event in events)
    assert value.close(timeout=2)


def test_cancel_fences_already_queued_readiness(renderer):
    value = renderer()
    deadline = time.monotonic() + 2
    while not value._events and time.monotonic() < deadline:
        time.sleep(0.005)
    value.cancel()
    assert all(event.kind in ("failed", "closed") for event in value.poll())
    failed, _ = wait_for(value, "failed")
    assert failed.payload["code"] == "cancelled"
    assert value.close(timeout=2)


def test_cleanup_failure_is_explicit_and_process_exit_is_confirmed(renderer):
    value = renderer(cleanup_failure_renderer)
    wait_for(value, "ready")
    assert value.close(timeout=2)
    events = value.poll()
    assert next(event for event in events if event.kind == "closed").payload["cleanup_error_type"] == "NativeCleanupError"
    assert next(event for event in events if event.kind == "failed").payload["code"] == "cleanup_failed"
    assert value.stopped


def test_ready_renderer_heartbeat_stall_is_bounded(renderer, monkeypatch):
    monkeypatch.setattr(implementation, "HEARTBEAT_TIMEOUT", 0.1)
    value = renderer(heartbeat_stall_renderer)
    wait_for(value, "ready")
    failed, _ = wait_for(value, "failed")
    assert failed.payload["code"] == "heartbeat_timeout"
    assert value.close(timeout=2)


def test_reported_failure_drains_following_clean_close_and_preserves_order(renderer):
    value = renderer(reported_failure_renderer)
    failed, events = wait_for(value, "failed")
    assert failed.payload["code"] == "native_render_failed"
    assert [event.kind for event in events] == ["failed", "closed"]
    assert events[-1].payload["snapshot_pins_released"]
    assert events[-1].payload["sdk_owner_released"]
    assert value.close(timeout=2)
    assert value.stopped


def test_memory_failure_code_crosses_owned_transport_with_clean_close(renderer):
    payload = {"code": "memory_exhausted"}
    assert implementation._event({"token": "owner", "kind": "failed", "payload": payload},
                                 "owner").payload == payload
    value = renderer(memory_failure_renderer)
    failed, events = wait_for(value, "failed")
    assert failed.payload == payload
    assert value.close(timeout=2)
    events.extend(value.poll())
    assert any(event.kind == "closed" and event.payload["sdk_owner_released"] for event in events)


@pytest.mark.parametrize("stage", ["construct", "read"])
def test_texture_preparation_preserves_memory_failure_cause(monkeypatch, tmp_path, stage):
    import PySide6.QtGui as qt_gui
    from amika.avatar import snapshot as snapshot_module

    class Reader:
        @staticmethod
        def setAllocationLimit(value):
            pass

        def __init__(self, path):
            if stage == "construct":
                raise MemoryError("deterministic decoder allocation failure")

        def setDecideFormatFromContent(self, value):
            pass

        def setAutoTransform(self, value):
            pass

        def format(self):
            return b"png"

        def size(self):
            return SimpleNamespace(width=lambda: 1, height=lambda: 1)

        def read(self):
            raise MemoryError("deterministic decoded image allocation failure")

    monkeypatch.setattr(qt_gui, "QImageReader", Reader)
    monkeypatch.setattr(snapshot_module, "asset_names", lambda selected: ("private.png",))
    selected = SimpleNamespace(_directory=tmp_path, descriptor=SimpleNamespace(
        model_json=json.dumps({"FileReferences": {"Textures": ["private.png"]}})))
    with pytest.raises(MemoryError):
        implementation._validate_textures(selected)


def test_reported_failure_without_close_is_bounded_and_retains_original_code(renderer):
    started = time.monotonic()
    value = renderer(failure_without_close_renderer)
    failed, events = wait_for(value, "failed", timeout=4)
    assert failed.payload == {"code": "cleanup_failed", "native_failure_code": "native_render_failed"}
    assert not any(event.kind == "ready" for event in events)
    assert time.monotonic() - started < 4
    assert value.close(timeout=2)


@pytest.mark.parametrize("command", [None, 7, {}, {"kind": "unknown"},
    {"kind": "activate", "geometry": [1, 2, 0, 0]}, {"kind": "expression", "expression": ""}])
def test_invalid_commands_return_false_without_gui_caller_exception(renderer, command):
    value = renderer()
    assert not value.send(command)


@pytest.mark.parametrize("image", ["not-base64", png(implementation.MAX_WIDTH + 1), png(overflow=True)])
def test_png_admission_rejects_bad_dimensions_encoding_and_inflated_size(image):
    with pytest.raises(implementation.RenderWireError):
        implementation.validate_png(image)


def test_latest_reports_replace_while_control_events_remain_ordered():
    value = implementation.RendererProcess.__new__(implementation.RendererProcess)
    value.cancelled = threading.Event()
    value._lock = threading.Lock()
    value._events, value._latest = implementation.deque(), {}
    value._terminal_code = None
    value._publish(implementation.RendererEvent("expression_ack", {"id": "a", "accepted": True}))
    for frames in range(100):
        value._publish(implementation.RendererEvent("report", {"report": report(frames)}))
    value._publish(implementation.RendererEvent("expression_ack", {"id": "b", "accepted": True}))
    events = value.poll()
    assert [event.payload["id"] for event in events if event.kind == "expression_ack"] == ["a", "b"]
    assert len([event for event in events if event.kind == "report"]) == 1
    assert events[-1].payload["report"]["frames"] == 99


def test_terminal_failure_precedes_queued_activation_and_readiness():
    value = implementation.RendererProcess.__new__(implementation.RendererProcess)
    value.cancelled = threading.Event()
    value._lock = threading.Lock()
    value._events, value._latest = implementation.deque(), {}
    value._terminal_code = None
    value._publish(implementation.RendererEvent("ready", {"report": report()}))
    value._publish(implementation.RendererEvent("activated", {"id": "old-session"}))
    value._publish(implementation.RendererEvent("failed", {"code": "worker_crash"}))
    assert [event.kind for event in value.poll()] == ["failed"]


def test_failed_candidate_does_not_stop_previous_active_renderer(renderer):
    previous = renderer()
    wait_for(previous, "ready")
    assert previous.send({"kind": "activate", "id": "previous-session"})
    wait_for(previous, "activated")
    candidate = renderer(crashing_renderer)
    failed, _ = wait_for(candidate, "failed")
    assert failed.payload["code"] == "worker_crash"
    assert candidate.close(timeout=2)
    assert not previous.stopped
    assert previous.send({"kind": "expression", "id": "still-active", "expression": "smile"})
    ack, _ = wait_for(previous, "expression_ack")
    assert ack.payload["accepted"]


def test_duplex_parser_preserves_many_frames_before_eof():
    parent, child = socket.socketpair()
    packets = [{"index": index} for index in range(implementation.MAX_CONTROL + 3)]
    stream = implementation._PacketStream()
    try:
        child.sendall(b"".join(implementation._encode(packet) for packet in packets))
        child.shutdown(socket.SHUT_WR)
        received = []
        deadline = time.monotonic() + 1
        while time.monotonic() < deadline:
            received.extend(stream.pump(parent))
            if stream.eof and not stream.incoming:
                break
        assert received == packets
    finally:
        parent.close()
        child.close()


def test_duplex_parser_rejects_oversized_header_before_body():
    parent, child = socket.socketpair()
    try:
        child.sendall(struct.pack("!I", implementation.MAX_PACKET + 1))
        with pytest.raises(implementation.RenderWireError):
            implementation._PacketStream().pump(parent)
    finally:
        parent.close()
        child.close()


@pytest.mark.parametrize("backend", ["legacy", "native-core"])
@pytest.mark.parametrize("native_close_fails", [False, True, "texture", "pin_oserror", "pin_invalid", "bank-close",
    "missing-context", "memory-before-overlay", "memory-loop", "memory-signal", "memory-tick", "memory-tick-state",
    "context-signal-memory-state"])
def test_child_native_cleanup_keeps_pins_through_exception_and_exit(
        lease, monkeypatch, native_close_fails, backend, native_selection):
    if backend == "legacy" and native_close_fails == "bank-close":
        return
    import PySide6.QtCore as qt_core
    import PySide6.QtWidgets as qt_widgets
    from amika.avatar import snapshot as snapshot_module
    from amika.avatar.file_worker import lease_to_wire

    events = []
    state = {"pinned": False, "banks_pinned": False}
    original_collection = (700, 7, 9)
    collection = [original_collection]
    active_collection = (100_000, 7, 9) if backend == "native-core" else original_collection
    monkeypatch.setattr(implementation, "gc", SimpleNamespace(
        get_threshold=lambda: collection[0],
        set_threshold=lambda *value: collection.__setitem__(0, value)))

    class Pins:
        def __enter__(self):
            if native_close_fails == "pin_oserror":
                raise OSError("deterministic pin cleanup uncertainty")
            if native_close_fails == "pin_invalid":
                raise ModelValidationError("deterministic rejected snapshot")
            state["pinned"] = True
            events.append("pin")

        def __exit__(self, *args):
            assert not state["banks_pinned"]
            assert collection[0] == active_collection
            events.append("unpin")
            state["pinned"] = False

    class BankPins:
        def __enter__(self):
            assert state["pinned"]
            state["banks_pinned"] = True
            events.append("bank-pin")
            return SimpleNamespace(bundle="fixture-bundle", svg_sources={})

        def __exit__(self, *args):
            assert state["pinned"]
            events.append("bank-unpin")
            if native_close_fails == "bank-close":
                raise OSError("deterministic bank handle cleanup uncertainty")
            state["banks_pinned"] = False

    class Overlay:
        resource_cleanup_error = None
        render_error = None
        _owns_sdk = True

        def __init__(self, *args, **kwargs):
            events.append("overlay-created")
            if native_close_fails == "memory-tick-state":
                self.render_error = "memory_exhausted"
            if backend == "native-core":
                assert state["banks_pinned"]
                assert kwargs["bank_bundle"] == "fixture-bundle"
                assert kwargs["model_session"] == 7
                assert kwargs["framing_options"] == native_selection["framing"]
            self._failure_callback = None
            self.failed = SimpleNamespace(connect=lambda cb: setattr(self, "_failure_callback", cb))
            self.closed = SimpleNamespace(connect=lambda cb: None)

        def setWindowOpacity(self, value):
            pass

        def setWindowFlag(self, flag, enabled):
            assert flag == qt_core.Qt.WindowType.WindowTransparentForInput and enabled is True

        def setAttribute(self, *args):
            pass

        def show(self):
            if native_close_fails in ("memory-signal", "context-signal-memory-state"):
                self.render_error = "memory_exhausted"
                self._failure_callback("context_lost" if native_close_fails == "context-signal-memory-state"
                                       else "memory_exhausted")

        def check_context(self):
            if native_close_fails == "memory-tick":
                raise MemoryError("deterministic timer allocation failure")
            return True

        def isValid(self):
            return native_close_fails != "missing-context"

        def close(self):
            assert state["pinned"]
            assert collection[0] == active_collection
            if backend == "native-core":
                assert state["banks_pinned"]
            events.append("native-close")
            if native_close_fails is True:
                raise RuntimeError("deterministic native close failure")
            self._owns_sdk = False

        def isVisible(self):
            return self._owns_sdk

    class App:
        def __init__(self, argv):
            events.append("app-created")
            if native_close_fails == "memory-before-overlay":
                raise MemoryError("deterministic allocation failure before native ownership")

        def setQuitOnLastWindowClosed(self, value):
            pass

        def exec(self):
            if native_close_fails == "missing-context":
                state["check_initial_context"]()
                return
            if native_close_fails == "memory-loop":
                raise MemoryError("deterministic GUI loop allocation failure")
            raise RuntimeError("deterministic GUI loop failure")

        def quit(self):
            pass

    class Timer:
        def __init__(self):
            self._callback = None
            self.timeout = SimpleNamespace(connect=lambda cb: setattr(self, "_callback", cb))

        def setSingleShot(self, enabled):
            assert enabled

        @staticmethod
        def singleShot(delay_ms, callback):
            assert delay_ms > 0
            state["check_initial_context"] = callback

        def setTimerType(self, timer_type):
            assert timer_type == qt_core.Qt.TimerType.PreciseTimer

        def start(self, delay_ms):
            assert 1 <= delay_ms <= 20
            if native_close_fails in ("memory-tick", "memory-tick-state"):
                self._callback()

        def stop(self):
            pass

    class Transport:
        def __init__(self, *args):
            self.finish = threading.Event()
            self.failed = threading.Event()
            self.thread = SimpleNamespace(join=lambda timeout: None)

        def emit(self, kind, payload):
            events.append((kind, payload))
            if kind == "closed" and native_close_fails in (True, "bank-close"):
                assert state["pinned"]

    class IsolatedExit(BaseException):
        pass

    def exit_child(code):
        assert state["pinned"]
        assert collection[0] == original_collection
        if backend == "native-core":
            assert state["banks_pinned"]
        events.append("os-exit")
        raise IsolatedExit()

    monkeypatch.setattr(snapshot_module, "pin_snapshot", lambda lease, *, writable_ancestors: Pins())
    def validate(lease):
        assert state["pinned"]
        if native_close_fails == "texture":
            raise implementation.RenderWireError("invalid_texture")

    monkeypatch.setattr(implementation, "_validate_textures", validate)
    monkeypatch.setattr(qt_widgets, "QApplication", App)
    monkeypatch.setattr(qt_core, "QTimer", Timer)
    monkeypatch.setitem(sys.modules, "amika.avatar.overlay", SimpleNamespace(AvatarOverlay=Overlay))
    if backend == "native-core":
        selection = dict(native_selection, bank={"fixture": True})
        monkeypatch.setattr(implementation, "_launch", lambda data, token: (selection, 7))
        monkeypatch.setitem(sys.modules, "amika.avatar.core_window", SimpleNamespace(CoreAvatarOverlay=Overlay))
        monkeypatch.setitem(sys.modules, "amika.avatar.bank_assets", SimpleNamespace(
            bank_selection_from_wire=lambda selected: selected,
            pin_bank_assets=lambda selected: BankPins()))
    monkeypatch.setattr(implementation, "_ChildTransport", Transport)
    monkeypatch.setattr(implementation, "os", SimpleNamespace(_exit=exit_child))
    parent, child = socket.socketpair()
    try:
        implementation._send_packet(parent, {"token": "fixture-token", "kind": "launch",
            "lease": lease_to_wire(lease), "prototype_motion": False}, limit=implementation.MAX_REQUEST)
        if native_close_fails in (True, "bank-close"):
            with pytest.raises(IsolatedExit):
                implementation._run_renderer(child, "fixture-token")
            assert "unpin" not in events
            assert events[-1] == "os-exit"
        else:
            implementation._run_renderer(child, "fixture-token")
            if native_close_fails == "memory-before-overlay":
                assert "overlay-created" not in events and "app-created" in events
            elif native_close_fails in ("texture", "pin_oserror", "pin_invalid"):
                assert "overlay-created" not in events and "app-created" not in events
                code = next(payload for kind, payload in (event for event in events if isinstance(event, tuple))
                            if kind == "failed")["code"]
                assert code == ("invalid_texture" if native_close_fails == "texture" else "invalid_snapshot")
            else:
                assert events.index("native-close") < events.index("unpin")
            if native_close_fails == "missing-context":
                assert ("failed", {"code": "native_render_failed"}) in events
            if native_close_fails in ("memory-before-overlay", "memory-loop", "memory-signal",
                                       "memory-tick", "memory-tick-state", "context-signal-memory-state"):
                code = next(payload for kind, payload in (event for event in events if isinstance(event, tuple))
                            if kind == "failed")["code"]
                assert code == ("context_lost" if native_close_fails == "context-signal-memory-state"
                                else "memory_exhausted")
            assert not state["pinned"]
        final = next(payload for kind, payload in (event for event in events if isinstance(event, tuple))
                     if kind == "closed")
        assert collection[0] == original_collection
        assert final["snapshot_pins_released"] is not (
            native_close_fails in (True, "bank-close", "pin_oserror"))
        if native_close_fails == "pin_oserror":
            assert final["cleanup_error_type"] == "SnapshotCleanupError"
        elif native_close_fails == "bank-close":
            assert final["cleanup_error_type"] == "BankCleanupError"
        elif native_close_fails is not True:
            assert final["cleanup_error_type"] is None
    finally:
        parent.close()
        child.close()


@pytest.mark.parametrize("original", [(700, 7, 9), (150_000, 8, 12), (0, 5, 6)])
@pytest.mark.parametrize("enabled", [True, False])
def test_native_frame_collection_restores_configuration_on_error(monkeypatch, original, enabled):
    values = [original]
    def forbidden():
        raise AssertionError("The scope must not change the enabled state.")
    fake = SimpleNamespace(get_threshold=lambda: values[0],
        set_threshold=lambda *value: values.__setitem__(0, value),
        enable=forbidden, disable=forbidden, isenabled=lambda: enabled)
    monkeypatch.setattr(implementation, "gc", fake)
    with pytest.raises(RuntimeError, match="fixture failure"):
        with implementation._frame_collection("native-core"):
            assert values[0] == (max(original[0], 100_000) if original[0] else 0, *original[1:])
            assert fake.isenabled() is enabled
            raise RuntimeError("fixture failure")
    assert values[0] == original and fake.isenabled() is enabled


def test_legacy_frame_collection_does_not_read_or_mutate_gc(monkeypatch):
    def forbidden(*args):
        raise AssertionError("Legacy rendering retains its process configuration.")
    monkeypatch.setattr(implementation, "gc", SimpleNamespace(get_threshold=forbidden,
        set_threshold=forbidden, enable=forbidden, disable=forbidden))
    with implementation._frame_collection("legacy"):
        pass


@pytest.mark.parametrize("format_name", ["Format_ARGB32", "Format_ARGB32_Premultiplied",
    "Format_RGBA8888", "Format_RGB32"])
def test_native_snapshot_alpha_matches_qt_sampling(format_name):
    from PySide6.QtGui import QColor, QImage
    image = QImage(19, 17, getattr(QImage.Format, format_name))
    image.fill(QColor(20, 80, 150, 64))
    for index, (x, y) in enumerate((x, y) for y in range(0, 17, 8) for x in range(0, 19, 8)):
        image.setPixelColor(x, y, QColor(200, 110, 70, (0, 1, 127, 254, 255)[index % 5]))
    values = [image.pixelColor(x, y).alpha() for y in range(0, 17, 8) for x in range(0, 19, 8)]
    expected = {"zero": values.count(0), "opaque": values.count(255),
        "partial": sum(0 < value < 255 for value in values)}
    result = implementation._snapshot_alpha(image)
    assert result == expected and all(type(value) is int for value in result.values())


def test_native_snapshot_alpha_handles_padded_rgba_rows():
    from PySide6.QtGui import QImage
    data = bytearray(24 * 9)
    for y in range(9):
        for x in range(3):
            data[y * 24 + x * 4 + 3] = 255 if y == 8 else 127
    image = QImage(data, 3, 9, 24, QImage.Format.Format_RGBA8888)
    assert implementation._snapshot_alpha(image) == {"zero": 0, "opaque": 1, "partial": 1}


def test_native_snapshot_alpha_rejects_null_and_oversized_values():
    from PySide6.QtGui import QImage
    for image in (QImage(), QImage(513, 1, QImage.Format.Format_RGBA8888)):
        with pytest.raises(implementation.RenderWireError):
            implementation._snapshot_alpha(image)


@pytest.mark.parametrize("with_frames", [False, True])
def test_spawn_only_passes_socket_token_and_optional_shared_frame_handles(lease, monkeypatch, with_frames):
    arguments = []
    original = implementation.mp.get_context("spawn")

    class Context:
        def __getattr__(self, name):
            return getattr(original, name)

        def Process(self, **kwargs):
            arguments.append(kwargs["args"])
            raise RuntimeError("synthetic spawn failure")

    monkeypatch.setattr(implementation.mp, "get_context", lambda method: Context())
    value = implementation.RendererProcess(lease, scene_frames=with_frames)
    failed, _ = wait_for(value, "failed")
    assert failed.payload["code"] == "worker_failed"
    assert len(arguments[0]) == (3 if with_frames else 2)
    assert isinstance(arguments[0][0], socket.socket)
    assert isinstance(arguments[0][1], str) and len(arguments[0][1]) == 32
    if with_frames:
        frames = arguments[0][2]
        assert isinstance(frames, implementation.SceneFrameBuffer)
        # Each ctypes array is reduced to its shared heap handle during spawn.
        # A private copy of the model, lease or RGBA payload must never travel here.
        assert len(frames._pixels) == 2
        assert all(hasattr(pixels, "_wrapper") for pixels in frames._pixels)
    assert value.close(timeout=1)


def test_process_handle_close_failure_retains_retry_ownership(lease, monkeypatch):
    value = implementation.RendererProcess.__new__(implementation.RendererProcess)
    value._cleanup_lock = threading.Lock()
    value._channels, value._child_stopped = [], False
    value._natural_exitcode = None
    attempts = []

    def close():
        attempts.append("close")
        if len(attempts) == 1:
            raise OSError("synthetic handle retention")

    process = SimpleNamespace(pid=None, close=close)
    value._process = process
    assert not value._release(0.01)
    assert value._process is process
    assert value._release(0.01)
    assert value._process is None


@pytest.mark.parametrize("valid", [True, False])
def test_actual_child_codec_rejects_invalid_compressed_texture_after_valid_header(tmp_path, valid):
    from PySide6.QtGui import QImageReader

    directory = tmp_path / ("amika-avatar-" + "b" * 32)
    directory.mkdir()
    texture = directory / "asset-0001.png"
    if valid:
        texture.write_bytes(base64.b64decode(png()))
    else:
        def chunk(kind, data):
            return (struct.pack("!I", len(data)) + kind + data
                    + struct.pack("!I", zlib.crc32(kind + data)))
        texture.write_bytes(b"\x89PNG\r\n\x1a\n"
            + chunk(b"IHDR", struct.pack("!IIBBBBB", 8, 8, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", b"invalid-compressed-body") + chunk(b"IEND", b""))
    moc = directory / "asset-0000.moc3"
    path = directory / "snapshot.model3.json"
    descriptor = ModelDescriptor(path, (moc, texture), (), (), (), (), model_json=json.dumps({
        "Version": 3, "FileReferences": {"Moc": moc.name, "Textures": [texture.name]}}))
    value = SnapshotLease(descriptor, (), directory, tmp_path,
        known_files=(moc.name, texture.name, path.name, "manifest.json"), manifest_json='{"version":1}')
    previous = QImageReader.allocationLimit()
    try:
        if valid:
            implementation._validate_textures(value)
        else:
            with pytest.raises(implementation.RenderWireError) as error:
                implementation._validate_textures(value)
            assert error.value.code == "invalid_texture"
    finally:
        QImageReader.setAllocationLimit(previous)


def fallback_renderer(channel, token, frames, *, hardware_failure, trace):
    """Two real isolated processes with deterministic graphics outcomes."""
    try:
        packet = implementation._receive_packet(channel, limit=implementation.MAX_REQUEST)
        selection, generation = implementation._launch(packet, token)
        mode = selection.get("graphics", "system")
        with trace.open("a", encoding="utf-8") as output:
            output.write(json.dumps([mode, generation, token]) + "\n")
        if mode == "system":
            if hardware_failure == "crash":
                os._exit(19)
            emit(channel, token, "failed", {"code": hardware_failure})
            closed(channel, token)
            return
        value = report() | {"graphics_mode": mode}
        emit(channel, token, "ready", {"report": value, "expressions": [], "png": png()})
        while True:
            command = implementation._receive_packet(channel)["command"]
            if command["kind"] == "close":
                closed(channel, token)
                return
            assert command["kind"] == "activate" and command["target"] == "scene"
            sequence = frames.publish(1, 1, b"\x12\x34\x56\xff")
            emit(channel, token, "activated", {"id": command["id"], "target": "scene",
                "before_frame": 2, "report": value | {"frames": 3}, "scene_sequence": sequence})
    finally:
        channel.close()


@pytest.mark.parametrize("hardware_failure", ["crash", "native_render_failed"])
def test_automatic_graphics_fallback_delivers_only_the_cpu_worker(renderer, monkeypatch, tmp_path,
                                                                   hardware_failure):
    trace = tmp_path / "worker-attempts.jsonl"
    monkeypatch.setattr(implementation, "_run_renderer", partial(
        fallback_renderer, hardware_failure=hardware_failure, trace=trace))
    worker = renderer(target=None, timeout=7, model_session=17)
    ready, events = wait_for(worker, "ready", timeout=7)
    attempts = [json.loads(line) for line in trace.read_text(encoding="utf-8").splitlines()]
    assert [attempt[:2] for attempt in attempts] == [["system", 17], ["software", 17]]
    assert attempts[0][2] != attempts[1][2] == worker.token
    assert [event.kind for event in events] == ["ready"]
    assert ready.payload["report"]["graphics_mode"] == "software"
    assert worker.renderer_selection == {"backend": "legacy"}
    assert worker.send({"kind": "activate", "target": "scene", "id": "cpu-chat"})
    activated, events = wait_for(worker, "activated")
    assert [event.kind for event in events] == ["activated"]
    frame = worker.read_scene_frame()
    assert (frame.model_session, frame.sequence, frame.rgba) == (
        17, activated.payload["scene_sequence"], b"\x12\x34\x56\xff")
    assert worker.close(timeout=2)
    assert [event.kind for event in worker.poll()] == ["closed"]


@pytest.mark.parametrize(("code", "ready", "selection"), [
    ("invalid_snapshot", False, "auto"), ("invalid_texture", False, "auto"),
    ("worker_protocol", False, "auto"), ("cleanup_failed", False, "auto"),
    ("worker_crash", True, "auto"), ("native_render_failed", False, "software"),
    ("native_render_failed", False, "native-core"),
])
def test_graphics_fallback_preserves_terminal_failures(lease, native_selection, monkeypatch,
                                                       code, ready, selection):
    attempts = []
    def fail(self, lease, motion, timeout, target, selected, deadline):
        attempts.append(selected)
        return code, None, None, ready
    monkeypatch.setattr(implementation.RendererProcess, "_attempt", fail)
    preference = {"auto": {"backend": "legacy"}, "native-core": native_selection,
                  "software": {"backend": "legacy", "graphics": "software"}}[selection]
    worker = implementation.RendererProcess(lease, renderer_selection=preference)
    failed, _ = wait_for(worker, "failed")
    assert failed.payload == {"code": code}
    assert attempts == [preference]
    assert worker.close(timeout=1)


@pytest.mark.parametrize("intent", ["close", "cancel"])
def test_graphics_fallback_honors_shutdown_at_handoff(lease, monkeypatch, intent):
    attempts = []
    def stop_during_first(self, lease, motion, timeout, target, selected, deadline):
        attempts.append(selected)
        if intent == "close":
            assert self.send({"kind": "close"})
        else:
            self.cancel()
        return "worker_crash", None, None, False
    monkeypatch.setattr(implementation.RendererProcess, "_attempt", stop_during_first)
    worker = implementation.RendererProcess(lease)
    failed, events = wait_for(worker, "failed")
    assert failed.payload["code"] == ("cancelled" if intent == "cancel" else "worker_crash")
    assert [event.kind for event in events] == ["failed"]
    assert attempts == [{"backend": "legacy"}]
    assert worker.close(timeout=1)


def test_graphics_fallback_spends_one_startup_deadline(lease, monkeypatch):
    attempts = []
    def time_out(self, lease, motion, timeout, target, selected, deadline):
        attempts.append((selected.get("graphics", "system"), deadline))
        return "timeout", None, None, False
    monkeypatch.setattr(implementation.RendererProcess, "_attempt", time_out)
    worker = implementation.RendererProcess(lease)
    failed, _ = wait_for(worker, "failed")
    assert failed.payload == {"code": "timeout"}
    assert [mode for mode, _ in attempts] == ["system", "software"]
    assert attempts[0][1] < attempts[1][1] == worker.deadline
    assert worker.close(timeout=1)


@pytest.mark.parametrize("intent", ["close", "cancel"])
def test_graphics_fallback_shutdown_before_cpu_spawn(lease, monkeypatch, intent):
    original_attempt = implementation.RendererProcess._attempt
    owners, lifecycle = [], []

    def fail_hardware(self, lease, motion, timeout, target, selection, deadline):
        if selection == {"backend": "legacy"}:
            return "worker_crash", None, None, False
        owners.append(self)
        return original_attempt(self, lease, motion, timeout, target, selection, deadline)

    def construct_process(**kwargs):
        lifecycle.append("constructed")
        if intent == "close":
            assert owners[0].send({"kind": "close"})
        else:
            owners[0].cancel()
        return SimpleNamespace(pid=None, start=lambda: lifecycle.append("started"),
                               close=lambda: lifecycle.append("closed"))

    monkeypatch.setattr(implementation.RendererProcess, "_attempt", fail_hardware)
    monkeypatch.setattr(implementation.mp, "get_context",
                        lambda method: SimpleNamespace(Process=construct_process))
    worker = implementation.RendererProcess(lease, scene_frames=False)
    failed, _ = wait_for(worker, "failed")
    assert failed.payload == {"code": "cancelled"}
    assert lifecycle == ["constructed", "closed"]
    assert worker.close(timeout=1)
