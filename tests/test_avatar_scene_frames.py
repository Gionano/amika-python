"""Scene pixels and presentation acknowledgments across the renderer boundary."""

from concurrent.futures import ThreadPoolExecutor
from functools import partial
import multiprocessing

import pytest
from PySide6.QtGui import QColor, QImage

from amika.avatar import render_process as wire
from amika.avatar.scene_frames import (MAX_SCENE_HEIGHT, MAX_SCENE_WIDTH, SceneFrame,
                                       SceneFrameBuffer, next_scene_frame_ns, scene_tick_delay_ms)
from test_avatar_render_process import closed, emit, lease as lease, png, renderer as renderer, report, wait_for


@pytest.fixture
def frames():
    return SceneFrameBuffer(multiprocessing.get_context("spawn"), model_session=17)


def test_scene_clock_delivers_sixty_slots_per_second_including_readback_time():
    now = deadline = 0
    starts = []
    for _ in range(61):
        assert deadline <= now < deadline + 1_000_000
        starts.append(now)
        deadline = next_scene_frame_ns(deadline, now)
        complete = now + 6_000_000
        now = complete + scene_tick_delay_ms(deadline, complete) * 1_000_000
    assert starts[-1] == 1_000_000_000
    assert {b - a for a, b in zip(starts, starts[1:])} == {16_000_000, 17_000_000}


def test_missed_scene_slots_are_skipped_and_paused_clock_still_services_commands():
    first = next_scene_frame_ns(0, 0)
    late = 5 * first + 2_500_000
    assert scene_tick_delay_ms(first, late) == 1
    assert next_scene_frame_ns(first, late) == 6 * first
    assert scene_tick_delay_ms(None, late) == 20


def test_consumer_reads_owned_latest_rgba_from_its_generation(frames):
    assert frames.read() is None
    pixels = bytearray(b"\x01\x02\x03\x04")
    assert frames.publish(1, 1, pixels) == 1
    first = frames.read()
    pixels[0] = 9
    frames.publish(1, 1, pixels)
    frames.publish(2, 1, pixels * 2)
    assert frames.read(after=1) == SceneFrame(17, 3, 2, 1, bytes(pixels * 2))
    assert first == SceneFrame(17, 1, 1, 1, b"\x01\x02\x03\x04")
    assert frames.read(after=3) is None
    slot = frames._latest.value
    with frames._locks[slot]:
        frames._headers[slot][0] = 18
    assert frames.read() is None


def test_busy_slots_drop_work_without_waiting_or_advancing_the_frame(frames):
    assert frames.publish(1, 1, bytes(4)) == 1
    current = frames._latest.value
    with ThreadPoolExecutor(max_workers=1) as executor:
        with frames._locks[current]:
            assert executor.submit(frames.read).result(timeout=2) is None
        with frames._locks[1 - current]:
            assert executor.submit(frames.publish, 1, 1, bytes(4)).result(timeout=2) == 0
    assert frames.read().sequence == 1
    assert frames.publish(1, 1, bytes(4)) == 2


@pytest.mark.parametrize(("width", "height", "pixels"), [
    (False, 1, bytes(4)), (1, 0, b""), (MAX_SCENE_WIDTH + 1, 1, b""),
    (1, MAX_SCENE_HEIGHT + 1, b""), (2, 1, bytes(7)), (2, 1, bytes(9)),
])
def test_invalid_frame_cannot_replace_previous_publication(frames, width, height, pixels):
    frames.publish(1, 1, bytes(4))
    with pytest.raises(ValueError):
        frames.publish(width, height, pixels)
    assert frames.read() == SceneFrame(17, 1, 1, 1, bytes(4))


def test_first_frame_needs_both_witch_and_transparency_and_delivers_straight_rgba(frames):
    image = QImage(16, 16, QImage.Format.Format_ARGB32_Premultiplied)
    for alpha in (0, 255):
        image.fill(QColor(0, 0, 0, alpha))
        assert wire._publish_scene_image(image, frames, first=True) == 0
        assert frames.read() is None
    image.fill(QColor(0, 0, 0, 0))
    image.setPixelColor(8, 0, QColor(255, 0, 0, 128))
    assert wire._publish_scene_image(image, frames, first=True) == 1
    frame = frames.read()
    assert (frame.width, frame.height) == (16, 16)
    assert frame.rgba[:4] == bytes(4)
    assert frame.rgba[8 * 4:9 * 4] == bytes((255, 0, 0, 128))


def test_scene_commands_and_proof_reject_ambiguous_destinations():
    command = {"kind": "surface", "id": "next", "target": "scene"}
    assert wire._command(command) == command
    for invalid in ({"kind": "surface", "id": "next"}, dict(command, target="other"),
                    dict(command, scene_sequence=2)):
        with pytest.raises(wire.RenderWireError):
            wire._command(invalid)
    valid = {"id": "next", "before_frame": 2, "report": report(3), "target": "scene",
             "scene_sequence": 1}
    def event(payload):
        return wire._event({"token": "owned", "kind": "surface_ack", "payload": payload}, "owned")
    assert event(valid).payload == valid
    for invalid in (dict(valid, scene_sequence=True), dict(valid, scene_sequence=0),
                    dict(valid, before_frame=3), dict(valid, report=report(3, visible=True)),
                    dict(valid, target="desktop"), {k: v for k, v in valid.items() if k != "scene_sequence"}):
        with pytest.raises(wire.RenderWireError):
            event(invalid)


def scene_worker(channel, token, frames, *, fault=None):
    """Send real cross-process RGBA and deterministic acknowledgments."""
    with channel:
        launch = wire._receive_packet(channel, limit=wire.MAX_REQUEST)
        assert frames.model_session == launch["model_session"]
        emit(channel, token, "ready", {"report": report(), "expressions": [], "png": png()})
        rendered = 2
        while True:
            command = wire._receive_packet(channel, timeout=10)["command"]
            if command["kind"] == "close":
                closed(channel, token)
                return
            target = command["target"]
            kind = "activated" if command["kind"] == "activate" else "surface_ack"
            if fault == "wrong_target" and command["id"] == "back":
                target = "desktop"
            payload = {"id": command["id"], "target": target, "before_frame": rendered,
                       "report": report(rendered + 1, visible=target == "desktop")}
            rendered += 1
            if target == "scene":
                pixels = bytes((frames.model_session, rendered, int(frames.streaming), 255))
                seq = frames.publish(1, 1, pixels)
                payload["scene_sequence"] = 1 if fault == "old_frame" else seq
            emit(channel, token, kind, payload)


def test_spawned_renderer_shares_fresh_scene_switches_and_releases_pixels_on_close(renderer):
    process = renderer(scene_worker, timeout=6, model_session=17, scene_frames=True)
    process.set_scene_streaming(False)
    ready, _ = wait_for(process, "ready", timeout=8)
    assert ready.payload["report"]["renderer_hidden"] and process.read_scene_frame() is None
    assert process.send({"kind": "activate", "id": "start", "target": "scene"})
    activated, _ = wait_for(process, "activated")
    frame = process.read_scene_frame()
    assert activated.payload["scene_sequence"] == frame.sequence
    assert frame == SceneFrame(17, 1, 1, 1, bytes((17, 3, 0, 255)))
    assert activated.payload["report"]["renderer_visible"] is False
    assert process.send({"kind": "surface", "id": "float", "target": "desktop"})
    desktop, _ = wait_for(process, "surface_ack")
    assert desktop.payload["report"]["renderer_visible"]
    assert process.read_scene_frame(after=1) is None
    process.set_scene_streaming(True)
    assert process.send({"kind": "surface", "id": "back", "target": "scene"})
    staged, _ = wait_for(process, "surface_ack")
    assert staged.payload["scene_sequence"] == 2 and staged.payload["report"]["renderer_hidden"]
    assert process.read_scene_frame(after=1) == SceneFrame(17, 2, 1, 1, bytes((17, 5, 1, 255)))
    assert process.close(timeout=3) and process.stopped
    assert process.read_scene_frame() is None
    assert frame.rgba == bytes((17, 3, 0, 255))


@pytest.mark.parametrize("fault", ["old_frame", "wrong_target"])
def test_spawned_worker_cannot_reuse_an_activation_or_acknowledge_another_target(renderer, fault):
    process = renderer(partial(scene_worker, fault=fault), timeout=6, model_session=17, scene_frames=True)
    wait_for(process, "ready", timeout=8)
    assert process.send({"kind": "activate", "id": "start", "target": "scene"})
    wait_for(process, "activated")
    assert process.send({"kind": "surface", "id": "float", "target": "desktop"})
    wait_for(process, "surface_ack")
    assert process.send({"kind": "surface", "id": "back", "target": "scene"})
    failed, events = wait_for(process, "failed")
    assert failed.payload["code"] == "worker_protocol"
    assert all(event.kind != "surface_ack" for event in events)
    assert process.read_scene_frame() is None


def test_scene_size_command_validates_bounds_and_rejects_bad_fields():
    admitted = wire._command({"kind": "scene_size", "id": "sz1", "width": 1035, "height": 1536})
    assert admitted == {"kind": "scene_size", "id": "sz1", "width": 1035, "height": 1536}
    for bad in (
        {"kind": "scene_size", "id": "sz2", "width": 63, "height": 512},
        {"kind": "scene_size", "id": "sz3", "width": MAX_SCENE_WIDTH + 1, "height": 512},
        {"kind": "scene_size", "id": "sz4", "width": 690, "height": MAX_SCENE_HEIGHT + 1},
        {"kind": "scene_size", "id": "sz5", "width": True, "height": 1024},
        {"kind": "scene_size", "id": "sz6", "width": 690, "height": 1024, "extra": 1},
    ):
        with pytest.raises(wire.RenderWireError):
            wire._command(bad)
    ack = wire._event({"token": "t", "kind": "scene_size_ack", "payload": {"id": "sz1"}}, "t")
    assert ack.kind == "scene_size_ack" and ack.payload == {"id": "sz1"}
