"""Parent-side renderer ownership fixtures; no child, native avatar, or GPU."""

from copy import deepcopy
from pathlib import Path
import multiprocessing
import sys

import pytest
from PySide6.QtCore import QEventLoop, QTimer
from PySide6.QtWidgets import QApplication

from amika.avatar.render_process import RendererEvent
from amika.avatar.scene_frames import SceneFrame, SceneFrameBuffer
from amika.audio.clock import PlaybackClock
from amika.avatar.playback_events import event_to_wire, playback_event
from amika.ui.avatar_proxy import NativeAvatarProxy


class Process:
    def __init__(self):
        self.batches = []
        self.commands = []
        self.stopped = False
        self.cancelled = False
        self.close_allowed = True
        self.send_allowed = True
        self.close_timeouts = []
        self.scene_frame = None
        self.reads = []
        self.streaming = True

    def read_scene_frame(self, after=0):
        self.reads.append(after)
        return self.scene_frame

    def set_scene_streaming(self, enabled):
        self.streaming = enabled

    def poll(self):
        return self.batches.pop(0) if self.batches else ()

    def emit(self, *events):
        self.batches.append(events)

    def send(self, command):
        if not self.send_allowed:
            return False
        self.commands.append(dict(command))
        return True

    def cancel(self):
        self.cancelled = True

    def close(self, *, timeout):
        self.close_timeouts.append(timeout)
        if self.close_allowed:
            self.stopped = True
        return self.stopped


def report(frames, *, visible=False):
    return {"frames": frames, "error_type": None, "resource_cleanup_error_type": None,
            "renderer_visible": visible}


def activated(identity, frames, *, before=1):
    return RendererEvent("activated", {"id": identity, "before_frame": before,
                                       "report": report(frames, visible=True)})


def closed_flags():
    return {"window_closed": True, "sdk_owner_released": True,
            "snapshot_pins_released": True, "cleanup_error_type": None}


@pytest.fixture
def proxy_fixture():
    app = QApplication.instance() or QApplication([])
    proxies = []

    def create(*, renderer_selection=None, model_session=1):
        process = Process()
        lease = object()

        def factory(selected, *, prototype_motion, **options):
            assert selected is lease and not prototype_motion
            if renderer_selection is None:
                assert options == {}
            else:
                assert options == {"renderer_selection": renderer_selection,
                                   "model_session": model_session}
            return process

        proxy = NativeAvatarProxy(lease, process_factory=factory,
                                  renderer_selection=renderer_selection, model_session=model_session)
        proxies.append(proxy)
        observations = {"ready": [], "activated": [], "failed": [], "released": [],
                        "closed": [], "expression": [], "configure": [], "playback": []}
        proxy.ready.connect(lambda: observations["ready"].append(True))
        proxy.activated.connect(lambda: observations["activated"].append(True))
        proxy.failed.connect(observations["failed"].append)
        proxy.lease_released.connect(observations["released"].append)
        proxy.closed.connect(lambda: observations["closed"].append(True))
        proxy.expression_applied.connect(observations["expression"].append)
        proxy.overlay_configured.connect(observations["configure"].append)
        proxy.playback_applied.connect(observations["playback"].append)
        return proxy, process, lease, observations

    yield create
    for proxy in proxies:
        proxy.timer.stop()
    assert app is not None


def ready(proxy, process):
    payload = report(1)
    if proxy.renderer_selection["backend"] == "native-core":
        payload["renderer_backend"] = "native-core"
        payload["model_generation"] = proxy.model_session
    process.emit(RendererEvent("ready", {"report": payload, "expressions": ["happy", "calm"]}))
    proxy._poll()
    assert proxy.render_ready


def test_terminal_failure_beats_same_batch_activation_without_releasing_live_child(proxy_fixture):
    proxy, process, lease, seen = proxy_fixture()
    ready(proxy, process)
    assert proxy.activate()
    identity = process.commands[-1]["id"]
    process.emit(activated(identity, 2), RendererEvent("failed", {"code": "worker_crash"}))
    proxy._poll()
    assert seen["failed"] == ["worker_crash"]
    assert not seen["activated"] and not proxy.isVisible()
    assert not seen["released"] and proxy._owns_sdk
    process.stopped = True
    proxy._poll()
    proxy._poll()
    assert seen["released"] == [lease] and seen["closed"] == [True]
    assert not proxy._owns_sdk and not proxy.render_ready


def test_only_matching_activation_with_a_new_frame_can_show_avatar(proxy_fixture):
    proxy, process, _, seen = proxy_fixture()
    ready(proxy, process)
    assert proxy.activate([10, 20, 420, 620])
    identity = process.commands[-1]["id"]
    process.emit(activated("unowned", 2), activated(identity, 1))
    proxy._poll()
    assert not seen["activated"] and not proxy.isVisible()
    process.emit(activated(identity, 2))
    proxy._poll()
    assert seen["activated"] == [True] and proxy.isVisible()


def ack_surface(proxy, process, kind, frames, target, sequence=0):
    payload = {"id": process.commands[-1]["id"], "target": target,
               "before_frame": frames - 1, "report": report(frames, visible=target == "desktop")}
    if target == "scene":
        payload["scene_sequence"] = sequence
    process.emit(RendererEvent(kind, payload))
    proxy._poll()


@pytest.mark.parametrize("backend", ["legacy", "native-core"])
def test_only_current_shared_frame_proves_scene_activation_and_same_worker_switch(proxy_fixture, backend):
    selection = {"backend": "legacy"} if backend == "legacy" else native_selection()
    proxy, process, _, seen = proxy_fixture(renderer_selection=selection, model_session=4)
    ready(proxy, process)
    assert proxy.activate(target="scene")
    assert process.commands[-1]["target"] == "scene"
    first = SceneFrame(4, 12, 1, 1, bytes((71, 82, 93, 104)))
    process.scene_frame = SceneFrame(3, 15, 1, 1, bytes(4))
    ack_surface(proxy, process, "activated", 2, "scene", sequence=12)
    assert seen["activated"] == [] and proxy.presentation_pending and proxy.scene_image().isNull()
    process.scene_frame = SceneFrame(4, 11, 1, 1, bytes(4))
    proxy._poll()
    assert seen["activated"] == []
    proxy.set_scene_streaming(False)
    process.scene_frame = first
    proxy._poll()
    assert seen["activated"] == [True] and proxy.presentation_target == "scene"
    assert not proxy.isVisible() and proxy.presentation is None and not proxy.presentation_pending
    retained = proxy.scene_image()
    assert retained.pixelColor(0, 0).getRgb() == (71, 82, 93, 104)
    updates, targets = [], []
    proxy.scene_frame_changed.connect(lambda: updates.append(proxy.scene_image().pixelColor(0, 0).alpha()))
    proxy.presentation_target_changed.connect(targets.append)
    process.scene_frame = SceneFrame(4, 13, 1, 1, bytes((2, 3, 4, 5)))
    proxy._poll()
    assert not updates and not process.streaming
    proxy.set_scene_streaming(True)
    proxy._poll()
    proxy._poll()
    assert updates == [5] and retained.pixelColor(0, 0).getRgb() == (71, 82, 93, 104)

    geometry = [-400, 28, 420, 620]
    assert proxy.set_presentation_target("desktop", geometry)
    assert process.commands[-1]["kind"] == "surface" and process.commands[-1]["geometry"] == geometry
    ack_surface(proxy, process, "surface_ack", 3, "desktop")
    assert targets == ["desktop"] and proxy.isVisible() and proxy.scene_image().isNull()
    assert proxy.set_presentation_target("scene")
    ack_surface(proxy, process, "surface_ack", 4, "scene", sequence=14)
    assert proxy.presentation_pending and proxy.scene_image().isNull()
    process.scene_frame = SceneFrame(4, 14, 1, 1, bytes((1, 2, 3, 4)))
    proxy._poll()
    assert targets == ["desktop", "scene"] and not seen["failed"] and not process.stopped
    assert seen["activated"] == [True] and proxy.scene_image().pixelColor(0, 0).alpha() == 4
    proxy.close()
    assert proxy.scene_image().isNull() and len(updates) == 1


@pytest.mark.skipif(sys.platform != "win32", reason="uses the Windows scene notification")
def test_scene_publication_wakes_qt_with_control_timer_stopped(proxy_fixture):
    proxy, process, _, _ = proxy_fixture()
    frames = SceneFrameBuffer(multiprocessing.get_context("spawn"), proxy.model_session)
    process.scene_frame_source = lambda: frames
    process.read_scene_frame = frames.read
    ready(proxy, process)
    assert proxy.activate(target="scene")
    first = frames.publish(1, 1, bytes((20, 30, 40, 255)))
    ack_surface(proxy, process, "activated", 2, "scene", sequence=first)
    proxy.timer.stop()
    assert proxy._notified_frames is frames

    loop = QEventLoop()
    timeout = QTimer()
    timeout.setSingleShot(True)
    timeout.timeout.connect(loop.quit)
    proxy.scene_frame_changed.connect(loop.quit)
    frames.publish(1, 1, bytes((50, 60, 70, 255)))
    timeout.start(1000)
    loop.exec()
    assert timeout.isActive()
    timeout.stop()
    assert proxy.scene_image().pixelColor(0, 0).getRgb() == (50, 60, 70, 255)

    proxy.set_scene_streaming(False)
    assert proxy._notified_frames is None
    proxy.set_scene_streaming(True)
    assert proxy._notified_frames is frames
    proxy.close()
    assert proxy._notified_frames is None


def test_scene_activation_timeout_retires_without_publishing_stale_image(proxy_fixture, monkeypatch):
    from amika.ui import avatar_proxy

    proxy, process, _, seen = proxy_fixture()
    ready(proxy, process)
    assert proxy.activate(target="scene")
    ack_surface(proxy, process, "activated", 2, "scene", sequence=1)
    deadline = proxy._surface_request.frame_deadline
    monkeypatch.setattr(avatar_proxy.time, "monotonic", lambda: deadline + .01)
    proxy._poll()
    assert seen["failed"] == ["renderer_protocol"] and seen["activated"] == []
    assert process.cancelled and proxy.scene_image().isNull()


def test_tray_presentation_requires_ack_and_keeps_the_active_renderer(proxy_fixture):
    proxy, process, _, seen = proxy_fixture()
    ready(proxy, process)
    assert proxy.presentation is None and not proxy.set_presentation(visible=False, click_through=False)
    assert proxy.activate()
    process.emit(activated(process.commands[-1]["id"], 2))
    proxy._poll()
    assert proxy.presentation == (True, False)
    assert proxy.set_presentation(visible=False, click_through=True)
    command = process.commands[-1]
    assert command["kind"] == "presentation" and proxy.presentation_pending and proxy.isVisible()
    assert not proxy.set_presentation(visible=True, click_through=False)
    hidden = {"visible": False, "click_through": True, "edit_mode": False}
    process.emit(RendererEvent("presentation_ack", {"id": "stale", **hidden}))
    proxy._poll()
    assert proxy.presentation_pending and proxy.isVisible()
    process.emit(RendererEvent("presentation_ack", {"id": command["id"], **hidden}))
    proxy._poll()
    assert proxy.presentation == (False, True) and not proxy.isVisible() and not proxy.presentation_pending
    assert proxy.render_ready and not process.stopped and seen["activated"] == [True]
    assert proxy.set_presentation(visible=True, click_through=True, edit_mode=True)
    assert not proxy.edit_mode
    process.emit(RendererEvent("presentation_ack", {"id": process.commands[-1]["id"],
                                                    "visible": True, "click_through": True, "edit_mode": True}))
    proxy._poll()
    assert proxy.isVisible() and proxy.presentation == (True, True) and proxy.edit_mode and not seen["failed"]


def test_caption_coalesces_stream_updates_and_clear_uses_only_one_pending_slot(proxy_fixture):
    proxy, process, _, _ = proxy_fixture()
    assert not proxy.set_caption('before activation')
    ready(proxy, process)
    assert proxy.activate()
    process.emit(activated(process.commands[-1]['id'], 2))
    proxy._poll()
    assert proxy.set_caption('first') and proxy.set_caption('latest')
    proxy._poll()
    sent = process.commands[-1]
    assert sent['kind'] == 'caption' and sent['text'] == 'latest'
    assert proxy.set_caption('interrupted') and proxy.set_caption('')
    proxy._poll()
    assert process.commands[-1] == sent
    process.emit(RendererEvent('caption_ack', {'id': sent['id']}))
    proxy._poll()
    assert process.commands[-1]['kind'] == 'caption' and process.commands[-1]['text'] == ''


def test_superseded_activation_ack_cannot_show_current_selection(proxy_fixture):
    proxy, process, _, seen = proxy_fixture()
    ready(proxy, process)
    assert proxy.activate()
    previous = process.commands[-1]["id"]
    assert proxy.activate()
    current = process.commands[-1]["id"]
    assert current != previous
    process.emit(activated(previous, 2))
    proxy._poll()
    assert not seen["activated"]
    process.emit(activated(current, 3))
    proxy._poll()
    assert seen["activated"] == [True]


def test_expression_acknowledgments_require_owned_id_and_actual_acceptance(proxy_fixture):
    proxy, process, _, seen = proxy_fixture()
    ready(proxy, process)
    proxy.set_expression("happy")
    rejected = process.commands[-1]["id"]
    process.emit(RendererEvent("expression_ack", {"id": rejected, "accepted": False}))
    proxy._poll()
    assert not seen["expression"]
    proxy.set_expression("calm")
    accepted = process.commands[-1]["id"]
    process.emit(RendererEvent("expression_ack", {"id": "unowned", "accepted": True}),
                 RendererEvent("expression_ack", {"id": accepted, "accepted": True}),
                 RendererEvent("expression_ack", {"id": accepted, "accepted": True}))
    proxy._poll()
    assert seen["expression"] == ["calm"]


@pytest.mark.parametrize("selection", [None, "neutral", "netral"])
def test_native_neutral_clear_without_an_asset_uses_owned_canonical_ack(proxy_fixture, selection):
    proxy, process, _, seen = proxy_fixture(renderer_selection=native_selection(), model_session=7)
    ready(proxy, process)
    proxy._expressions = ()
    proxy.set_expression(selection)
    command = process.commands[-1]
    assert command["kind"] == "expression" and command["expression"] == "neutral"
    process.emit(RendererEvent("expression_ack", {"id": "foreign", "accepted": True}),
                 RendererEvent("expression_ack", {"id": command["id"], "accepted": False}))
    proxy._poll()
    assert not seen["expression"]
    proxy.set_expression(selection)
    accepted = process.commands[-1]["id"]
    process.emit(RendererEvent("expression_ack", {"id": accepted, "accepted": True}),
                 RendererEvent("expression_ack", {"id": accepted, "accepted": True}))
    proxy._poll()
    assert seen["expression"] == ["neutral"] and not proxy._expression_commands


@pytest.mark.parametrize("state", ["not_ready", "closed", "failed", "stopped"])
def test_neutral_clear_cannot_be_sent_to_an_unready_or_retired_owner(proxy_fixture, state):
    proxy, process, _, _ = proxy_fixture(renderer_selection=native_selection(), model_session=7)
    if state != "not_ready":
        ready(proxy, process)
    if state == "closed":
        proxy._closing = True
    elif state == "failed":
        proxy._failed = True
    elif state == "stopped":
        process.stopped = True
    with pytest.raises(ValueError):
        proxy.set_expression(None)
    assert not process.commands


@pytest.mark.parametrize("selection", [True, {}, [], "", "bad\0name", "\ud800", "absent"])
def test_invalid_native_selection_cannot_enqueue_a_clear(proxy_fixture, selection):
    proxy, process, _, _ = proxy_fixture(renderer_selection=native_selection(), model_session=7)
    ready(proxy, process)
    with pytest.raises(ValueError):
        proxy.set_expression(selection)
    assert not process.commands and not proxy._expression_commands


def test_close_fences_late_expression_and_readiness_without_gui_wait(proxy_fixture):
    proxy, process, _, seen = proxy_fixture()
    ready(proxy, process)
    proxy.set_expression("happy")
    identity = process.commands[-1]["id"]
    proxy.close()
    assert not process.close_timeouts
    process.emit(RendererEvent("expression_ack", {"id": identity, "accepted": True}),
                 RendererEvent("ready", {"report": report(2), "expressions": ["happy"]}))
    proxy._poll()
    assert seen["ready"] == [True] and not seen["expression"]


def test_normal_closed_event_does_not_release_lease_until_child_stops(proxy_fixture):
    proxy, process, lease, seen = proxy_fixture()
    ready(proxy, process)
    proxy.close()
    process.emit(RendererEvent("closed", {"window_closed": True, "sdk_owner_released": True,
        "snapshot_pins_released": True, "cleanup_error_type": None}))
    proxy._poll()
    assert not seen["released"] and not seen["closed"] and not seen["failed"]
    process.stopped = True
    proxy._poll()
    proxy.close()
    assert seen["released"] == [lease] and seen["closed"] == [True]
    assert not proxy.isVisible() and not proxy._owns_sdk


@pytest.mark.parametrize("close_first", [False, True])
def test_already_stopped_child_admits_queued_closed_evidence_before_release(
        proxy_fixture, close_first):
    proxy, process, lease, seen = proxy_fixture()
    ready(proxy, process)
    evidence_at_release = []
    proxy.lease_released.connect(lambda _: evidence_at_release.append(
        (dict(proxy.shutdown_flags), proxy.resource_cleanup_error)))
    process.emit(RendererEvent("closed", closed_flags()))
    process.stopped = True
    if close_first:
        proxy.close()
        assert not process.close_timeouts
    assert proxy.shutdown(timeout=0.25)
    assert evidence_at_release == [(closed_flags(), None)]
    assert proxy.shutdown_flags == closed_flags() and proxy.resource_cleanup_error is None
    assert seen["released"] == [lease] and seen["closed"] == [True]
    assert not seen["failed"]


def test_child_stopping_after_event_drain_keeps_its_final_close_proof(proxy_fixture, monkeypatch):
    proxy, process, lease, seen = proxy_fixture()
    ready(proxy, process)
    assert proxy.activate()
    process.emit(activated(process.commands[-1]["id"], 2))
    evidence_at_release = []
    proxy.lease_released.connect(lambda _: evidence_at_release.append(
        (dict(proxy.shutdown_flags), proxy.resource_cleanup_error)))
    drain = process.poll

    def finish_after_drain():
        events = drain()
        if not process.stopped:
            process.emit(RendererEvent("closed", closed_flags()))
            process.stopped = True
        return events

    monkeypatch.setattr(process, "poll", finish_after_drain)
    proxy._poll()
    assert evidence_at_release == [(closed_flags(), None)]
    assert seen["released"] == [lease] and seen["closed"] == [True]
    assert not seen["activated"] and not seen["failed"]


def test_reentrant_close_during_failure_drains_late_proof_before_release(proxy_fixture):
    proxy, process, lease, seen = proxy_fixture()
    evidence_at_release = []
    proxy.lease_released.connect(lambda _: evidence_at_release.append(
        (dict(proxy.shutdown_flags), proxy.resource_cleanup_error)))

    def close_on_failure(_):
        process.emit(RendererEvent("closed", closed_flags()))
        process.stopped = True
        proxy.close()

    proxy.failed.connect(close_on_failure)
    process.emit(RendererEvent("failed", {"code": "context_lost"}))
    proxy._poll()
    assert evidence_at_release == [(closed_flags(), None)]
    assert seen["failed"] == ["context_lost"] and seen["released"] == [lease]
    assert seen["closed"] == [True]


def test_shutdown_retry_preserves_lease_until_process_handles_close(proxy_fixture):
    proxy, process, lease, seen = proxy_fixture()
    process.close_allowed = False
    assert not proxy.shutdown(timeout=0)
    assert not seen["released"] and proxy._owns_sdk
    process.close_allowed = True
    process.emit(RendererEvent("closed", closed_flags()))
    assert proxy.shutdown(timeout=0.25)
    assert process.close_timeouts == [0, 0.25]
    assert seen["released"] == [lease] and seen["closed"] == [True]


def test_close_send_failure_cancels_only_its_owned_process(proxy_fixture):
    proxy, process, _, seen = proxy_fixture()
    process.send_allowed = False
    proxy.close()
    assert process.cancelled and not process.close_timeouts
    assert not seen["released"]


def test_closing_retains_terminal_failure_despite_a_clean_closed_payload(proxy_fixture):
    proxy, process, lease, seen = proxy_fixture()
    proxy.close()
    process.emit(RendererEvent("closed", closed_flags()),
                 RendererEvent("failed", {"code": "worker_crash"}))
    process.stopped = True
    proxy._poll()
    assert proxy.resource_cleanup_error == "worker_crash"
    assert proxy.report()["resource_cleanup_error_type"] == "worker_crash"
    assert seen["released"] == [lease]


@pytest.mark.parametrize("unconfirmed", ["window_closed", "sdk_owner_released", "snapshot_pins_released"])
def test_shutdown_cannot_accept_an_unconfirmed_native_cleanup_flag(proxy_fixture, unconfirmed):
    proxy, process, lease, seen = proxy_fixture()
    flags = closed_flags()
    flags[unconfirmed] = False
    process.emit(RendererEvent("closed", flags),
                 RendererEvent("failed", {"code": "cleanup_failed"}))
    assert not proxy.shutdown(timeout=0.25)
    assert process.stopped and seen["released"] == [lease]
    assert proxy.resource_cleanup_error


def test_stopped_child_without_closed_evidence_is_not_graceful_cleanup(proxy_fixture):
    proxy, process, lease, seen = proxy_fixture()
    assert not proxy.shutdown(timeout=0.25)
    assert process.stopped and seen["released"] == [lease]
    assert not proxy.shutdown_flags


def native_selection():
    root = Path.cwd() / ".local" / "proxy-fixture"
    return {"backend": "native-core", "core_dll": str(root / "Core.dll"),
        "core_sha256": "a" * 64, "shader_dir": str(root / "shaders"),
        "bank_directory": None, "bank": None,
        "framing": {"profile": "witch", "show_wings": True, "body_mode": "full"}}


def native_proxy(create):
    proxy, process, lease, seen = create(renderer_selection=native_selection(), model_session=7)
    ready(proxy, process)
    return proxy, process, lease, seen


def playback_clock():
    clock = PlaybackClock()
    token = clock.begin("t", "s", "a", sample_rate=1000, voice_frames=1000,
        pause_before_ms=200, pause_after_ms=200)
    return clock, token


def begin_event(*, sequence=1, session=7):
    clock, token = playback_clock()
    event = playback_event("begin", clock, token, model_session=session, sequence=sequence,
        cue={"emotion": "senang", "rhythm": {"step": .02, "envelope": [.8] * 50,
            "events": []}})
    return event_to_wire(event)


@pytest.mark.parametrize("session", [True, 0, -1, 1.0, 0x80000000])
def test_constructor_rejects_invalid_session_before_starting_process(session):
    app = QApplication.instance() or QApplication([])
    calls = []
    with pytest.raises(ValueError):
        NativeAvatarProxy(object(), model_session=session,
                          process_factory=lambda *args, **kwargs: calls.append(args))
    assert not calls and app is not None


def test_selection_is_owned_and_native_backend_readiness_is_required(proxy_fixture):
    selected = native_selection()
    proxy, process, _, seen = proxy_fixture(renderer_selection=selected, model_session=7)
    selected["framing"]["show_wings"] = False
    assert proxy.renderer_selection["framing"]["show_wings"] is True
    process.emit(RendererEvent("ready", {"report": report(1), "expressions": []}))
    proxy._poll()
    assert not proxy.render_ready and seen["failed"] == ["renderer_protocol"]
    assert process.cancelled


@pytest.mark.parametrize("generation", [None, True, 2, "1", 1.0])
def test_native_ready_requires_exact_owned_model_session(proxy_fixture, generation):
    proxy, process, _, seen = proxy_fixture(renderer_selection=native_selection(), model_session=1)
    payload = report(1)
    payload["renderer_backend"] = "native-core"
    if generation is not None:
        payload["model_generation"] = generation
    process.emit(RendererEvent("ready", {"report": payload, "expressions": []}))
    proxy._poll()
    assert not proxy.render_ready and seen["failed"] == ["renderer_protocol"]
    assert process.cancelled


@pytest.mark.parametrize("mode", ["legacy", "software", "native-core"])
def test_playback_delivery_owns_nested_data_and_matching_ack(proxy_fixture, mode):
    if mode == "native-core":
        proxy, process, _, seen = native_proxy(proxy_fixture)
    else:
        from amika.avatar.renderer_selection import compatibility_selection

        proxy, process, _, seen = proxy_fixture(renderer_selection=compatibility_selection(mode), model_session=7)
        ready(proxy, process)
    value = begin_event()
    assert proxy.send_playback_event(value)
    command = deepcopy(process.commands[-1])
    value["cue"]["rhythm"]["envelope"][0] = .01
    assert process.commands[-1] == command
    process.emit(RendererEvent("playback_ack", {"id": "unowned", "sequence": 1,
        "accepted": True}), RendererEvent("playback_ack", {"id": command["id"],
        "sequence": 1, "accepted": True}))
    proxy._poll()
    assert seen["playback"] == [1] and not seen["failed"]
    assert not proxy._playback_commands and not process.cancelled


def test_playback_backlog_keeps_latest_position_until_matching_ack(proxy_fixture):
    proxy, process, _, seen = native_proxy(proxy_fixture)
    clock, token = playback_clock()
    assert proxy.send_playback_event(begin_event())
    for sequence in range(2, 44):
        assert clock.advance(token, sequence * 10)
        latest = event_to_wire(playback_event("position", clock, token, model_session=7, sequence=sequence))
        assert proxy.send_playback_event(latest)
    latest["clock"]["processed_frames"] = 999
    begin, in_flight = process.commands
    assert [item["event"]["sequence"] for item in process.commands] == [1, 2]
    process.emit(RendererEvent("playback_ack", {"id": begin["id"], "sequence": 1, "accepted": True}))
    proxy._poll()
    assert seen["playback"] == [1] and len(process.commands) == 2
    process.emit(RendererEvent("playback_ack", {"id": in_flight["id"], "sequence": 2, "accepted": True}))
    proxy._poll()
    assert seen["playback"] == [1, 2]
    sent = process.commands[-1]["event"]
    assert sent["sequence"] == 43 and sent["clock"]["processed_frames"] == 430
    proxy._poll()
    assert len(process.commands) == 3 and not seen["failed"] and not process.cancelled


@pytest.mark.parametrize("operation", ["finish", "cancel"])
def test_playback_control_supersedes_deferred_position_without_waiting(proxy_fixture, operation):
    proxy, process, _, seen = native_proxy(proxy_fixture)
    clock, token = playback_clock()
    assert proxy.send_playback_event(begin_event())
    for sequence in (2, 3):
        assert clock.advance(token, sequence * 150)
        assert proxy.send_playback_event(playback_event("position", clock, token, model_session=7, sequence=sequence))
    result = clock.invalidate("cancelled") if operation == "finish" else None
    assert proxy.send_playback_event(playback_event(operation, clock, token, model_session=7, sequence=4, result=result))
    assert [item["event"]["operation"] for item in process.commands] == ["begin", "position", operation]
    assert process.commands[-1]["event"]["clock"]["processed_frames"] == 450
    for command in process.commands:
        process.emit(RendererEvent("playback_ack", {"id": command["id"],
            "sequence": command["event"]["sequence"], "accepted": True}))
        proxy._poll()
    assert seen["playback"] == [1, 2, 4]
    assert len(process.commands) == 3 and not seen["failed"] and not process.cancelled


@pytest.mark.parametrize("accepted,sequence", [(False, 1), (True, 2), (True, True)])
def test_rejected_or_mismatched_playback_ack_retires_child(
        proxy_fixture, accepted, sequence):
    proxy, process, lease, seen = native_proxy(proxy_fixture)
    assert proxy.send_playback_event(begin_event())
    identity = process.commands[-1]["id"]
    process.emit(RendererEvent("playback_ack", {"id": identity,
        "sequence": sequence, "accepted": accepted}))
    proxy._poll()
    assert process.cancelled and seen["failed"] == ["renderer_protocol"]
    assert not seen["playback"] and proxy._lease is lease and proxy._owns_sdk


def test_prior_model_callback_is_fenced_before_nested_admission(proxy_fixture):
    proxy, process, _, seen = native_proxy(proxy_fixture)
    assert not proxy.send_playback_event({"model_session": 6, "cue": object()})
    assert not proxy.send_playback_event(begin_event(session=6))
    assert not process.commands and not process.cancelled and not seen["failed"]
    assert proxy.send_playback_event(begin_event())


def test_duplicate_or_reordered_same_model_sequence_is_not_reenqueued(proxy_fixture):
    proxy, process, _, seen = native_proxy(proxy_fixture)
    assert proxy.send_playback_event(begin_event(sequence=2))
    assert not proxy.send_playback_event(begin_event(sequence=2))
    assert not proxy.send_playback_event(begin_event(sequence=1))
    assert len(process.commands) == 1 and not process.cancelled and not seen["failed"]


@pytest.mark.parametrize("failure", ["malformed", "queue", "not_ready", "bounded"])
def test_failed_active_playback_enqueue_retires_child_without_releasing_lease(
        proxy_fixture, failure):
    proxy, process, lease, seen = native_proxy(proxy_fixture)
    event = begin_event()
    if failure == "malformed":
        event["clock"]["owned"] = False
    elif failure == "queue":
        process.send_allowed = False
    elif failure == "not_ready":
        proxy.render_ready = False
    else:
        for sequence in range(1, 17):
            assert proxy.send_playback_event(begin_event(sequence=sequence))
        event = begin_event(sequence=17)
    assert not proxy.send_playback_event(event)
    assert seen["failed"] == ["playback_delivery_failed"] and process.cancelled
    assert not seen["released"] and proxy._lease is lease


def test_closing_proxy_does_not_forward_playback(proxy_fixture):
    proxy, process, _, seen = native_proxy(proxy_fixture)
    proxy.close()
    assert not proxy.send_playback_event({"model_session": 7})
    assert process.commands == [{"kind": "close"}] and not seen["failed"]


def test_relay_clock_failure_public_hook_retires_only_owned_child(proxy_fixture):
    proxy, process, lease, seen = native_proxy(proxy_fixture)
    assert proxy.retire_playback("playback_clock_changed") is False
    assert seen["failed"] == ["playback_clock_changed"] and process.cancelled
    assert proxy._lease is lease and not process.close_timeouts
    proxy.retire_playback("late_fault")
    assert seen["failed"] == ["playback_clock_changed"]


def test_framing_commands_have_explicit_options_and_owned_ack(proxy_fixture):
    proxy, process, _, seen = native_proxy(proxy_fixture)
    assert proxy.configure_overlay(show_wings=False, body_mode="half")
    command = process.commands[-1]
    assert command["kind"] == "configure"
    assert command["options"] == {"show_wings": False, "body_mode": "half"}
    process.emit(RendererEvent("configure_ack", {"id": "unowned", "accepted": True}),
        RendererEvent("configure_ack", {"id": command["id"], "accepted": True}))
    proxy._poll()
    assert seen["configure"] == [{"show_wings": False, "body_mode": "half"}]
    assert not proxy._configure_commands


@pytest.mark.parametrize("options", [{}, {"show_wings": 1}, {"body_mode": "other"},
    {"profile": "standard"}, {"config": {}}, {"click_through": True}])
def test_framing_rejects_unsupported_or_untyped_options(proxy_fixture, options):
    proxy, process, _, seen = native_proxy(proxy_fixture)
    with pytest.raises(ValueError):
        proxy.configure_overlay(**options)
    assert not process.commands and not seen["failed"]


def test_framing_rejection_and_queue_failure_leave_active_window_healthy(proxy_fixture):
    proxy, process, _, seen = native_proxy(proxy_fixture)
    assert proxy.configure_overlay(show_wings=False)
    process.emit(RendererEvent("configure_ack", {"id": process.commands[-1]["id"],
        "accepted": False}))
    proxy._poll()
    assert not seen["configure"] and not seen["failed"] and proxy.render_ready
    process.send_allowed = False
    assert not proxy.configure_overlay(body_mode="half")
    assert not process.cancelled and not proxy._configure_commands


def test_close_fences_late_playback_and_framing_ack(proxy_fixture):
    proxy, process, _, seen = native_proxy(proxy_fixture)
    assert proxy.send_playback_event(begin_event())
    playback_id = process.commands[-1]["id"]
    assert proxy.configure_overlay(body_mode="half")
    configure_id = process.commands[-1]["id"]
    proxy.close()
    process.emit(RendererEvent("playback_ack", {"id": playback_id, "sequence": 1,
        "accepted": True}), RendererEvent("configure_ack", {"id": configure_id,
        "accepted": True}))
    proxy._poll()
    assert not seen["playback"] and not seen["configure"]


def motion_proxy(create):
    proxy, process, lease, seen = native_proxy(create)
    proxy.activate()
    process.emit(activated(process.commands[-1]["id"], 2))
    proxy._poll()
    proxy._report["motion_groups"] = {"Probe": 2}
    seen.update(motion=[], cancelled=[], animation=[])
    proxy.motion_started.connect(seen["motion"].append)
    proxy.motion_cancelled.connect(seen["cancelled"].append)
    proxy.animation_events.connect(seen["animation"].append)
    return proxy, process, lease, seen


def motion_ack(identity, *, generation=1, accepted=True, track="action", session=7,
               kind="motion_start_ack"):
    return RendererEvent(kind, {"id": identity, "accepted": accepted,
        "model_session": session, "track": track, "generation": generation})


def animation_batch_event(sequence=1, *, frame=3, session=7):
    return RendererEvent("animation_events", {"model_session": session,
        "frame_generation": frame, "sequence": sequence, "events": [{"kind": "user",
        "track": "action", "generation": 1, "time": .25, "value": "opaque", "reason": None}]})


def test_motion_ack_supplies_owned_handle_and_cancel_requires_that_proof(proxy_fixture):
    from amika.avatar.animation_events import MotionHandle, motion_handle_to_wire
    proxy, process, _, seen = motion_proxy(proxy_fixture)
    identity = proxy.start_motion("Probe", 1, track="idle", loop=True, weight=.5)
    assert process.commands[-1] == {"kind": "motion_start", "id": identity,
        "model_session": 7, "group": "Probe", "index": 1, "track": "idle", "loop": True,
        "weight": .5}
    process.emit(motion_ack("unowned", generation=999, track="idle"),
                 motion_ack(identity, track="idle"))
    proxy._poll()
    handle = seen["motion"][0]
    assert handle == MotionHandle(7, "idle", 1)
    assert not proxy.cancel_motion(motion_handle_to_wire(handle))
    assert not proxy.cancel_motion(MotionHandle(7, "idle", 1))
    other, _, _, _ = motion_proxy(proxy_fixture)
    assert not other.cancel_motion(handle)
    assert proxy.cancel_motion(handle, fade_out=.25)
    command = process.commands[-1]
    assert command == {"kind": "motion_cancel", "id": command["id"], "model_session": 7,
        "track": "idle", "generation": 1, "fade_out": .25}
    process.emit(motion_ack(command["id"], track="idle", kind="motion_cancel_ack"))
    proxy._poll()
    assert seen["cancelled"] == [handle]


@pytest.mark.parametrize("changes", [{"session": 6}, {"track": "idle"},
    {"generation": True}, {"generation": 0}])
def test_bad_motion_ack_retires_owned_proxy_without_emitting_handle(proxy_fixture, changes):
    proxy, process, lease, seen = motion_proxy(proxy_fixture)
    identity = proxy.start_motion("Probe")
    process.emit(motion_ack(identity, **changes))
    proxy._poll()
    assert seen["failed"] == ["renderer_protocol"] and process.cancelled
    assert not seen["motion"] and not seen["released"]
    assert not proxy._motion_commands and lease is not None


def test_rejected_start_and_cancel_remain_healthy_without_false_success(proxy_fixture):
    proxy, process, _, seen = motion_proxy(proxy_fixture)
    identity = proxy.start_motion("Probe")
    process.emit(motion_ack(identity, accepted=False, generation=None))
    proxy._poll()
    assert not seen["motion"] and not proxy._motion_commands and not seen["failed"]
    identity = proxy.start_motion("Probe")
    process.emit(motion_ack(identity))
    proxy._poll()
    assert proxy.cancel_motion(seen["motion"][0])
    process.emit(motion_ack(process.commands[-1]["id"], kind="motion_cancel_ack", accepted=False))
    proxy._poll()
    assert not seen["cancelled"] and not seen["failed"] and not proxy._motion_commands


def test_old_idle_handle_survives_many_action_replacements(proxy_fixture):
    proxy, process, _, seen = motion_proxy(proxy_fixture)
    identity = proxy.start_motion("Probe", track="idle", loop=True)
    process.emit(motion_ack(identity, track="idle"))
    proxy._poll()
    idle = seen["motion"][0]
    for generation in range(2, 260):
        identity = proxy.start_motion("Probe")
        process.emit(motion_ack(identity, generation=generation))
        proxy._poll()
    assert not proxy._motion_commands and proxy.cancel_motion(idle)
    assert process.commands[-1]["generation"] == 1


def test_cancel_ack_generation_and_start_generation_replay_are_fenced(proxy_fixture):
    proxy, process, _, seen = motion_proxy(proxy_fixture)
    identity = proxy.start_motion("Probe")
    process.emit(motion_ack(identity, generation=10))
    proxy._poll()
    assert proxy.cancel_motion(seen["motion"][0])
    process.emit(motion_ack(process.commands[-1]["id"], generation=11, kind="motion_cancel_ack"))
    proxy._poll()
    assert seen["failed"] == ["renderer_protocol"] and not seen["cancelled"]
    second, child, _, observations = motion_proxy(proxy_fixture)
    identity = second.start_motion("Probe")
    child.emit(motion_ack(identity, generation=10))
    second._poll()
    identity = second.start_motion("Probe")
    child.emit(motion_ack(identity, generation=10))
    second._poll()
    assert observations["failed"] == ["renderer_protocol"] and len(observations["motion"]) == 1


def test_animation_batches_order_and_commit_before_reentrant_poll(proxy_fixture):
    proxy, process, _, seen = motion_proxy(proxy_fixture)
    proxy.animation_events.connect(lambda payload: proxy._poll())
    process.emit(animation_batch_event(), animation_batch_event(2, frame=4))
    process.emit(animation_batch_event(3, frame=5))
    proxy._poll()
    assert [item["sequence"] for item in seen["animation"]] == [1, 2]
    proxy._poll()
    assert [item["sequence"] for item in seen["animation"]] == [1, 2, 3]
    assert not seen["failed"]


@pytest.mark.parametrize("second", [animation_batch_event(1, frame=4),
    animation_batch_event(3, frame=4), animation_batch_event(2, frame=3)])
def test_duplicate_gap_and_frame_regression_fail_without_partial_event_emission(proxy_fixture, second):
    proxy, process, _, seen = motion_proxy(proxy_fixture)
    process.emit(animation_batch_event(), second)
    proxy._poll()
    assert len(seen["animation"]) == 1 and seen["failed"] == ["renderer_protocol"]
    assert process.cancelled


def test_old_model_animation_is_fenced_before_nested_admission(proxy_fixture):
    proxy, process, _, seen = motion_proxy(proxy_fixture)
    process.emit(RendererEvent("animation_events", {"model_session": 6, "events": object()}),
                 animation_batch_event())
    proxy._poll()
    assert len(seen["animation"]) == 1 and not seen["failed"]


@pytest.mark.parametrize("terminal", [RendererEvent("failed", {"code": "worker_crash"}),
    RendererEvent("closed", closed_flags())])
def test_terminal_same_batch_suppresses_motion_success_and_animation(proxy_fixture, terminal):
    proxy, process, _, seen = motion_proxy(proxy_fixture)
    identity = proxy.start_motion("Probe")
    process.emit(motion_ack(identity), animation_batch_event(), terminal)
    proxy._poll()
    assert not seen["motion"] and not seen["animation"] and not seen["released"]


def test_signal_closing_proxy_fences_detached_late_animation_batches(proxy_fixture):
    proxy, process, _, seen = motion_proxy(proxy_fixture)
    proxy.animation_events.connect(lambda payload: proxy.close())
    process.emit(animation_batch_event(), animation_batch_event(2, frame=4))
    proxy._poll()
    assert [item["sequence"] for item in seen["animation"]] == [1]
    assert proxy._closing


def test_motion_and_native_control_requests_share_bounded_pending_budget(proxy_fixture):
    proxy, process, _, seen = motion_proxy(proxy_fixture)
    assert proxy.send_playback_event(begin_event())
    assert proxy.configure_overlay(body_mode="half")
    for _ in range(14):
        assert proxy.start_motion("Probe")
    assert not proxy.start_motion("Probe")
    assert not proxy.configure_overlay(body_mode="full")
    assert not seen["failed"] and len(proxy._motion_commands) == 14
    identity = next(iter(proxy._motion_commands))
    process.emit(motion_ack(identity))
    proxy._poll()
    assert proxy.cancel_motion(seen["motion"][0])


def test_motion_requires_activation_catalogue_and_exact_options(proxy_fixture):
    proxy, _, _, _ = native_proxy(proxy_fixture)
    assert not proxy.start_motion("Probe")
    legacy, _, _, _ = proxy_fixture()
    assert not legacy.start_motion("Probe")
    proxy, process, _, seen = motion_proxy(proxy_fixture)
    for options in ({"group": "missing"}, {"group": "Probe", "index": 2},
                    {"group": "Probe", "index": True}, {"group": "Probe", "weight": float("nan")}):
        with pytest.raises(ValueError):
            proxy.start_motion(**options)
    process.send_allowed = False
    assert not proxy.start_motion("Probe") and not proxy._motion_commands and not seen["failed"]


def test_legacy_and_unactivated_proxy_reject_animation_batches(proxy_fixture):
    native, process, _, seen = native_proxy(proxy_fixture)
    process.emit(animation_batch_event())
    native._poll()
    assert seen["failed"] == ["renderer_protocol"]
    legacy, process, _, seen = proxy_fixture()
    ready(legacy, process)
    legacy.activate()
    process.emit(activated(process.commands[-1]["id"], 2))
    legacy._poll()
    process.emit(animation_batch_event(session=1))
    legacy._poll()
    assert seen["failed"] == ["renderer_protocol"]
