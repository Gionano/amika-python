"""Qt facade for an isolated native avatar; no SDK/model assets load here."""

import base64
from collections.abc import Mapping
from copy import deepcopy
from dataclasses import dataclass
import time
import uuid

from PySide6.QtCore import QObject, QTimer, Signal, Slot
from PySide6.QtGui import QImage

from amika.avatar.render_process import PRESENTATION_FIELDS, RendererProcess, _geometry
from amika.avatar.scene_frames import MAX_SCENE_HEIGHT, MAX_SCENE_WIDTH
from amika.avatar.caption_text import admit_caption
from amika.avatar.playback_events import MAX_COUNTER, event_to_wire, validate_playback_event
from amika.avatar.renderer_selection import renderer_selection as validate_renderer_selection
from amika.avatar.animation_events import (
    AnimationWireError, MotionHandle, animation_batch, motion_ack, motion_cancel_options,
    motion_handle, motion_start_options,
)


@dataclass
class _SurfaceRequest:
    acknowledgment: str
    identity: str
    target: str
    before_frame: int
    scene_sequence: int = 0
    frame_deadline: float = 0.


class NativeAvatarProxy(QObject):
    isolated = True
    ready = Signal()
    activated = Signal()
    failed = Signal(str)
    closed = Signal()
    lease_released = Signal(object)
    expression_applied = Signal(str)
    display_checked = Signal(str, object)
    overlay_configured = Signal(object)
    placement_changed = Signal(object)
    playback_applied = Signal(int)
    motion_started = Signal(object)
    motion_cancelled = Signal(object)
    animation_events = Signal(object)
    scene_frame_changed = Signal()
    presentation_target_changed = Signal(str)

    def __init__(self, lease, *, prototype_motion=False, process_factory=RendererProcess,
                 renderer_selection=None, model_session=1):
        super().__init__()
        if type(model_session) is not int or not 1 <= model_session <= MAX_COUNTER:
            raise ValueError("A positive model session is required.")
        self._lease = lease
        self.model_session = model_session
        self.renderer_selection = validate_renderer_selection(renderer_selection)
        options = {"prototype_motion": prototype_motion}
        if renderer_selection is not None:
            options.update(renderer_selection=deepcopy(self.renderer_selection),
                           model_session=model_session)
        elif model_session != 1:
            options["model_session"] = model_session
        self.process = process_factory(lease, **options)
        self._report = {"frames": 0, "error_type": None, "resource_cleanup_error_type": None}
        self._image = QImage()
        self._expressions = ()
        self._expression_commands = {}
        self._display_commands = {}
        self._playback_commands = {}
        self._playback_position_id = None
        self._pending_playback_position = None
        self._configure_commands = {}
        self._motion_commands = {}
        self._motion_owner = object()
        self._motion_generation = 0
        self._animation_sequence = self._animation_frame_generation = 0
        self._polling = False
        self._playback_sequence = 0
        self._surface_request = None
        self._target = "desktop"
        self._scene_sequence = 0
        self._scene_image = QImage()
        self._scene_streaming = True
        self._scene_size = None
        self._sent_scene_size = None
        self._frame_notifier = None
        self._notified_frames = None
        self._shown = False
        self._presentation = (True, False)
        self._edit_mode = False
        self._presentation_request = None
        self._caption_pending = self._caption_next = None
        self._caption_after = 0.0
        self._closing = False
        self._failed = False
        self._closed = False
        self.render_ready = False
        self.render_error = None
        self.resource_cleanup_error = None
        self.shutdown_flags = {}
        self._owns_sdk = True  # Resources/lease remain owned until child exit.
        self.timer = QTimer(self)
        self.timer.setInterval(15)
        self.timer.timeout.connect(self._poll)

    def show(self):
        self.timer.start()
        self._poll()

    def activate(self, geometry=None, *, target="desktop"):
        if self._closing or self._failed or not self.render_ready:
            return False
        return self._request_surface("activate", target, geometry)

    def _request_surface(self, kind, target, geometry):
        if target not in ("desktop", "scene"):
            raise ValueError("Unknown avatar presentation target.")
        identity = uuid.uuid4().hex
        command = {"kind": kind, "id": identity}
        if kind == "surface" or target == "scene":
            command["target"] = target
        if geometry is not None:
            command["geometry"] = geometry
        if not self.process.send(command):
            return False
        acknowledgment = "activated" if kind == "activate" else "surface_ack"
        self._surface_request = _SurfaceRequest(acknowledgment, identity, target, self._report["frames"])
        return True

    @property
    def presentation_target(self):
        return self._target

    def set_presentation_target(self, target, geometry=None):
        if (not self._shown or self._closing or self._failed or self.process.stopped
                or self.presentation_pending or self._display_commands):
            return False
        return target == self._target or self._request_surface("surface", target, geometry)

    def scene_image(self):
        if self._closing or self._failed or not self._shown or self._target != "scene":
            return QImage()
        return QImage(self._scene_image)

    def set_scene_streaming(self, enabled):
        if type(enabled) is not bool:
            raise ValueError("Scene streaming requires a Boolean.")
        if not self._closing and not self._failed and self._scene_streaming != enabled:
            self.process.set_scene_streaming(enabled)
            self._scene_streaming = enabled
            self._sync_frame_notifier()

    def set_scene_size(self, width, height):
        if (type(width) is not int or type(height) is not int
                or not 64 <= width <= MAX_SCENE_WIDTH or not 64 <= height <= MAX_SCENE_HEIGHT):
            raise ValueError("Invalid scene frame dimensions.")
        size = (width, height)
        self._scene_size = size
        self._flush_scene_size()

    def _flush_scene_size(self):
        if (self._scene_size is None or self._scene_size == self._sent_scene_size
                or self._closing or self._failed or not self.render_ready or self.process.stopped):
            return
        width, height = self._scene_size
        if self.process.send({"kind": "scene_size", "id": uuid.uuid4().hex,
                              "width": width, "height": height}):
            self._sent_scene_size = self._scene_size

    def _sync_frame_notifier(self):
        frames = None
        if self._target == "scene" and self._shown and self._scene_streaming:
            get_source = getattr(self.process, "scene_frame_source", None)
            frames = get_source() if get_source else None
        if frames is self._notified_frames:
            return
        self._stop_frame_notifier()
        if frames is not None and frames.frame_ready_handle:
            from PySide6.QtCore import QWinEventNotifier
            from shiboken6 import VoidPtr
            self._notified_frames = frames
            self._frame_notifier = QWinEventNotifier(VoidPtr(frames.frame_ready_handle), self)
            self._frame_notifier.activated.connect(self._poll)

    def _stop_frame_notifier(self):
        if self._frame_notifier is not None:
            # Qt borrows the HANDLE. Unregister before dropping the mapping owner.
            self._frame_notifier.setEnabled(False)
            self._frame_notifier.activated.disconnect(self._poll)
            self._frame_notifier.deleteLater()
            self._frame_notifier = None
            self._notified_frames = None

    def _acknowledge_surface(self, payload, request):
        if self._report.get("frames", 0) <= request.before_frame or self._report.get("error_type"):
            return
        if (payload.get("target", "desktop") != request.target
                or self._report.get("renderer_visible") is not (request.target == "desktop")):
            raise ValueError("Renderer activated an unexpected surface.")
        if request.target == "desktop":
            self._finish_surface(request)
        else:
            sequence = payload["scene_sequence"]
            if type(sequence) is not int or sequence <= self._scene_sequence:
                raise ValueError("Renderer acknowledged an old scene frame.")
            request.scene_sequence = sequence
            request.frame_deadline = time.monotonic() + 5

    def _finish_surface(self, request):
        self._surface_request = None
        self._target = request.target
        self._shown = True
        self._sync_frame_notifier()
        self._presentation, self._edit_mode = (True, False), False
        if request.target == "desktop":
            self._scene_image = QImage()
        if request.acknowledgment == "activated":
            self.activated.emit()
        else:
            self.presentation_target_changed.emit(request.target)

    def _read_scene_frame(self):
        request = self._surface_request
        if request is not None:
            if not request.scene_sequence:
                return
        elif not self._shown or self._target != "scene" or not self._scene_streaming:
            return
        after = max(self._scene_sequence, request.scene_sequence - 1) if request else self._scene_sequence
        frame = self.process.read_scene_frame(after=after)
        if (frame is None or frame.model_session != self.model_session
                or frame.sequence <= after):
            if request is not None and time.monotonic() >= request.frame_deadline:
                raise ValueError("Renderer scene frame was unavailable.")
            return
        from amika.avatar.scene_frames import MAX_SCENE_HEIGHT, MAX_SCENE_WIDTH
        if (not 0 < frame.width <= MAX_SCENE_WIDTH or not 0 < frame.height <= MAX_SCENE_HEIGHT
                or len(frame.rgba) != frame.width * frame.height * 4):
            raise ValueError("Invalid scene frame size.")
        # The frame owns immutable bytes. Detach the Qt image so widgets may safely
        # retain an implicitly-shared copy even after the worker and mapping close.
        image = QImage(frame.rgba, frame.width, frame.height, 4 * frame.width, QImage.Format.Format_RGBA8888).copy()
        if image.isNull():
            raise ValueError("Invalid scene image.")
        self._scene_sequence, self._scene_image = frame.sequence, image
        if request is None:
            self.scene_frame_changed.emit()
        else:
            self._finish_surface(request)

    def _update(self, payload):
        report = payload.get("report")
        if report is not None:
            self._report = deepcopy(report)
        png = payload.get("png")
        if png:
            data = base64.b64decode(png, validate=True)
            image = QImage.fromData(data, "PNG")
            if image.isNull() or image.width() > 512 or image.height() > 768:
                raise ValueError("Invalid renderer image")
            self._image = image
            self._report["snapshot_frames"] = self._report.get("frames", 0)

    def _fail(self, code):
        if self._failed or self._closing:
            return
        self._failed = True
        self._stop_frame_notifier()
        self.render_ready = False
        self.render_error = code
        self._report["error_type"] = code
        self._display_commands.clear()
        self._clear_playback_commands()
        self._configure_commands.clear()
        self._motion_commands.clear()
        self._surface_request = None
        self._scene_image = QImage()
        self._presentation_request = None
        self._caption_pending = self._caption_next = None
        self.failed.emit(code)

    @Slot()
    def _poll(self):
        if self._polling or self._closed:
            return
        self._polling = True
        try:
            self._poll_events()
            if self.process.stopped:
                # The controller can publish its final close proof while Qt
                # handles the preceding batch. Drain it before releasing the lease.
                self._poll_events()
                self._release()
        finally:
            self._polling = False

    def _poll_events(self):
        events = self.process.poll()
        # A terminal event already observed in this batch wins over an earlier
        # activation ACK. Never retire the old avatar for an already-dead child.
        terminal = next((event for event in events if event.kind == "failed"), None)
        ended = any(event.kind == "closed" for event in events)
        # A failed signal can synchronously close this proxy. Admit close proof
        # first so that same-batch graceful cleanup is visible during release.
        for event in events:
            if event.kind == "closed":
                self.shutdown_flags = deepcopy(event.payload)
                self.resource_cleanup_error = (self.resource_cleanup_error
                                               or event.payload.get("cleanup_error_type"))
                if not all(event.payload.get(key) is True for key in
                           ("window_closed", "sdk_owner_released", "snapshot_pins_released")):
                    self.resource_cleanup_error = self.resource_cleanup_error or "cleanup_failed"
        if terminal is not None:
            code = terminal.payload.get("code", "renderer_failed")
            if self._closing:
                self.resource_cleanup_error = self.resource_cleanup_error or code
            else:
                self._fail(code)
        for event in events:
            if event.kind in ("failed", "closed"):
                continue
            if self._closing or self._failed or ended or self.process.stopped:
                continue
            if (event.kind == "display_ack"
                    and event.payload.get("id") not in self._display_commands):
                continue
            if event.kind in ("activated", "surface_ack"):
                request = self._surface_request
                if (request is None or event.kind != request.acknowledgment
                        or event.payload.get("id") != request.identity):
                    continue
            try:
                if event.kind == "display_ack":
                    display_report = event.payload.get("report", {})
                    if (display_report.get("error_type")
                            or display_report.get("resource_cleanup_error_type")
                            or display_report.get("renderer_visible") is not True):
                        raise ValueError("Invalid display renderer report")
                self._update(event.payload)
                if event.kind == "ready":
                    if self._report.get("frames", 0) <= 0 or self._report.get("error_type"):
                        raise ValueError("Renderer has no successful frame")
                    if (self._report.get("renderer_backend", "legacy")
                            != self.renderer_selection["backend"]):
                        raise ValueError("Renderer backend differs from its selection")
                    if (self.renderer_selection["backend"] == "native-core"
                            and (type(self._report.get("model_generation")) is not int
                                 or self._report["model_generation"] != self.model_session)):
                        raise ValueError("Renderer model session differs from its selection")
                    self._expressions = tuple(event.payload.get("expressions", ()))
                    self.render_ready = True
                    self._flush_scene_size()
                    self.ready.emit()
                elif event.kind in ("activated", "surface_ack"):
                    self._acknowledge_surface(event.payload, request)
                elif event.kind == "expression_ack":
                    name = self._expression_commands.pop(event.payload.get("id"), None)
                    if name is not None and event.payload.get("accepted") is True:
                        self.expression_applied.emit(name)
                elif event.kind == "playback_ack":
                    identity = event.payload.get("id")
                    sequence = self._playback_commands.pop(identity, None)
                    if sequence is not None:
                        if (type(event.payload.get("sequence")) is not int
                                or event.payload["sequence"] != sequence
                                or event.payload.get("accepted") is not True):
                            raise ValueError("Playback delivery was not accepted")
                        if identity == self._playback_position_id:
                            self._playback_position_id = None
                        self.playback_applied.emit(sequence)
                elif event.kind == "configure_ack":
                    options = self._configure_commands.pop(event.payload.get("id"), None)
                    if options is not None and event.payload.get("accepted") is True:
                        self.overlay_configured.emit(deepcopy(options))
                elif event.kind == "presentation_ack":
                    pending = self._presentation_request
                    if pending is not None and event.payload.get("id") == pending[0]:
                        applied = tuple(event.payload[field] for field in PRESENTATION_FIELDS)
                        if any(type(value) is not bool for value in applied) or applied != pending[1]:
                            raise ValueError("Invalid overlay presentation acknowledgment")
                        self._presentation, self._edit_mode = applied[:2], applied[2]
                        self._presentation_request = None
                elif event.kind == "placement_changed" and self._shown and self._target == "desktop":
                    bounds = _geometry(event.payload["geometry"])
                    self.placement_changed.emit(bounds)
                elif event.kind == "caption_ack" and event.payload.get("id") == self._caption_pending:
                    self._caption_pending = None
                elif event.kind in ("motion_start_ack", "motion_cancel_ack"):
                    request = self._motion_commands.pop(event.payload.get("id"), None)
                    if request is not None:
                        start = event.kind == "motion_start_ack"
                        payload = motion_ack(event.payload, start=start)
                        options, handle = request
                        if (options["kind"] != ("motion_start" if start else "motion_cancel")
                                or payload["model_session"] != self.model_session
                                or payload["track"] != options["track"]
                                or not start and payload["generation"] != options["generation"]):
                            raise AnimationWireError()
                        if payload["accepted"]:
                            if not self._shown:
                                raise AnimationWireError()
                            if start:
                                if payload["generation"] <= self._motion_generation:
                                    raise AnimationWireError()
                                self._motion_generation = payload["generation"]
                                handle = MotionHandle(self.model_session, payload["track"],
                                    payload["generation"], self._motion_owner)
                                self.motion_started.emit(handle)
                            else:
                                self.motion_cancelled.emit(handle)
                elif event.kind == "animation_events":
                    # Old-model callbacks are fenced before nested admission,
                    # like obsolete consumed-PCM snapshots.
                    session = event.payload.get("model_session")
                    if (type(session) is int and session != self.model_session):
                        continue
                    payload = animation_batch(event.payload)
                    scene_ack = self._surface_request is not None and self._surface_request.scene_sequence
                    if (not (self._shown or scene_ack) or self.renderer_selection["backend"] != "native-core"
                            or payload["model_session"] != self.model_session
                            or payload["sequence"] != self._animation_sequence + 1
                            or payload["frame_generation"] <= self._animation_frame_generation):
                        raise AnimationWireError()
                    self._animation_sequence = payload["sequence"]
                    self._animation_frame_generation = payload["frame_generation"]
                    if self._shown:
                        self.animation_events.emit(deepcopy(payload))
                elif event.kind == "display_ack":
                    request = self._display_commands.pop(event.payload.get("id"), None)
                    if request is not None:
                        from amika.avatar.display_probe import validate_display_evidence
                        evidence = validate_display_evidence(event.payload["evidence"])
                        if (evidence["geometry"] != request[0]
                                or self._report.get("frames", 0) <= request[1]):
                            raise ValueError("Invalid display acknowledgment")
                        self.display_checked.emit(event.payload["id"], deepcopy(evidence))
            except (ValueError, TypeError, KeyError):
                self._fail("renderer_protocol")
                self.process.cancel()
        if not self._closing and not self._failed and not ended and not self.process.stopped:
            try:
                self._read_scene_frame()
            except (TypeError, ValueError, OSError):
                self._fail("renderer_protocol")
                self.process.cancel()
            self._flush_caption()
            self._flush_playback_position()

    def _release(self):
        if self._closed:
            return
        if not self.shutdown_flags:
            self.resource_cleanup_error = self.resource_cleanup_error or "unverified_native_cleanup"
        self._closed = True
        self._stop_frame_notifier()
        self._clear_playback_commands()
        self._scene_image = QImage()
        self._shown = self._owns_sdk = self.render_ready = False
        self.timer.stop()
        if self._lease is not None:
            lease, self._lease = self._lease, None
            self.lease_released.emit(lease)
        self.closed.emit()

    def get_expressions(self):
        return self._expressions

    def retire_playback(self, code="playback_failed"):
        # A child that misses a consumed-PCM event cannot safely retain its
        # speech state. Its resources remain owned until confirmed process exit.
        if self._closing or self._failed or self.process.stopped:
            return False
        if type(code) is not str or not code or len(code) > 64 or not all(
                char.isascii() and (char.isalnum() or char in "_.:-") for char in code):
            code = "playback_failed"
        self._fail(code)
        self.process.cancel()
        self.timer.start()
        return False

    def _retire_playback(self):
        return self.retire_playback("playback_delivery_failed")

    def send_playback_event(self, event):
        """Relay admitted audio-owner snapshots without acknowledging playback."""
        if self._closing or self._failed or self.process.stopped:
            return False
        session = (event.get("model_session") if isinstance(event, Mapping)
                   else getattr(event, "model_session", None))
        # Retired model callbacks can carry obsolete cue/clock data. Fence the
        # envelope before admitting that data against the healthy current child.
        if (type(session) is int and 1 <= session <= MAX_COUNTER
                and session != self.model_session):
            return False
        try:
            admitted = validate_playback_event(event)
        except (ValueError, TypeError, KeyError):
            self._retire_playback()
            return False
        if admitted.sequence <= self._playback_sequence:
            return False
        if not self.render_ready:
            return self._retire_playback()
        if admitted.operation == "position":
            # Positions are cumulative. Retain only the newest snapshot while
            # the worker acknowledges the current one.
            self._pending_playback_position = admitted
            self._playback_sequence = admitted.sequence
            return self._flush_playback_position()
        # A control carries its own clock snapshot and supersedes deferred
        # positions. It must still be queued before any later position.
        self._pending_playback_position = None
        if self._playback_queue_full():
            return self._retire_playback()
        if not self._enqueue_playback(admitted):
            return False
        self._playback_sequence = admitted.sequence
        return True

    def _clear_playback_commands(self):
        self._playback_commands.clear()
        self._playback_position_id = self._pending_playback_position = None

    def _playback_queue_full(self):
        return len(self._playback_commands) + len(self._configure_commands) + len(self._motion_commands) >= 16

    def _flush_playback_position(self):
        if (self._pending_playback_position is None or self._playback_position_id is not None
                or self._playback_queue_full()):
            return True
        event, self._pending_playback_position = self._pending_playback_position, None
        return self._enqueue_playback(event)

    def _enqueue_playback(self, admitted):
        identity = uuid.uuid4().hex
        command = {"kind": "playback", "id": identity, "event": event_to_wire(admitted)}
        if not self.process.send(command):
            return self._retire_playback()
        self._playback_commands[identity] = admitted.sequence
        if admitted.operation == "position":
            self._playback_position_id = identity
        return True

    def configure_overlay(self, **options):
        """Apply explicit framing changes to the current native Core renderer."""
        if (self._closing or self._failed or self.process.stopped or not self.render_ready
                or self.renderer_selection["backend"] != "native-core"):
            return False
        if (not options or set(options) - {"show_wings", "body_mode"}
                or ("show_wings" in options and type(options["show_wings"]) is not bool)
                or ("body_mode" in options and options["body_mode"] not in ("full", "half"))):
            raise ValueError("Unsupported native framing options")
        if len(self._playback_commands) + len(self._configure_commands) + len(self._motion_commands) >= 16:
            return False
        identity = uuid.uuid4().hex
        if not self.process.send({"kind": "configure", "id": identity, "options": dict(options)}):
            return False
        self._configure_commands[identity] = dict(options)
        return True

    def set_expression(self, name):
        from amika.avatar.expression_map import expression_selection
        selected = expression_selection(name)
        native_clear = selected is None and self.renderer_selection["backend"] == "native-core"
        if (self._closing or self._failed or self.process.stopped or not self.render_ready
                or not native_clear and name not in self._expressions):
            raise ValueError("Expression is unavailable")
        name = "neutral" if native_clear else name
        identity = uuid.uuid4().hex
        if not self.process.send({"kind": "expression", "id": identity, "expression": name}):
            raise RuntimeError("Renderer command queue is unavailable")
        self._expression_commands[identity] = name

    def start_motion(self, group, index=0, *, track="action", loop=None, weight=1.):
        """Start one admitted native motion; the ACK supplies its owned handle."""
        if (self._closing or self._failed or self.process.stopped or not self.render_ready
                or not self._shown or self.renderer_selection["backend"] != "native-core"):
            return False
        try:
            options = motion_start_options({"model_session": self.model_session,
                "group": group, "index": index, "track": track, "loop": loop, "weight": weight})
        except AnimationWireError:
            raise ValueError("Unsupported native motion selection") from None
        groups = self._report.get("motion_groups", {})
        count = groups.get(group) if isinstance(groups, Mapping) else None
        if type(count) is not int or not 1 <= count <= 64 or index >= count:
            raise ValueError("Motion is unavailable in the selected model catalogue")
        if len(self._playback_commands) + len(self._configure_commands) + len(self._motion_commands) >= 16:
            return False
        identity = uuid.uuid4().hex
        command = {"kind": "motion_start", "id": identity, **options}
        if not self.process.send(command):
            return False
        self._motion_commands[identity] = (command, None)
        return identity

    def cancel_motion(self, handle, *, fade_out=0.):
        """Cancel only an ACK-owned handle for this live model session."""
        if (self._closing or self._failed or self.process.stopped or not self.render_ready
                or not self._shown or self.renderer_selection["backend"] != "native-core"):
            return False
        try:
            handle = motion_handle(handle)
        except AnimationWireError:
            return False
        if handle._owner is not self._motion_owner or handle.model_session != self.model_session:
            return False
        try:
            options = motion_cancel_options({"model_session": handle.model_session,
                "track": handle.track, "generation": handle.generation, "fade_out": fade_out})
        except AnimationWireError:
            raise ValueError("Unsupported native motion cancellation") from None
        if len(self._playback_commands) + len(self._configure_commands) + len(self._motion_commands) >= 16:
            return False
        identity = uuid.uuid4().hex
        command = {"kind": "motion_cancel", "id": identity, **options}
        if not self.process.send(command):
            return False
        self._motion_commands[identity] = (command, handle)
        return True

    def report(self):
        result = deepcopy(self._report)
        result.update(isolated_renderer=True, error_type=self.render_error,
                      resource_cleanup_error_type=self.resource_cleanup_error)
        position, size = result.get("logical_position"), result.get("logical_size")
        if position is not None and size is not None:
            result["geometry"] = [*position, *size]
        return result

    def probe_context_loss(self):
        """Explicit diagnostic: tear down only this isolated Qt GL context."""
        if self._closing or self._failed or not self.render_ready or not self._shown:
            return False
        return self.process.send({"kind": "probe_context_loss", "id": uuid.uuid4().hex})

    def probe_display(self, geometry):
        """Explicit diagnostic of this child's framebuffer and owned capture crop."""
        if (self._closing or self._failed or not self.render_ready or not self.isVisible()
                or self._display_commands or self.presentation_pending):
            return None
        if (not isinstance(geometry, (tuple, list)) or len(geometry) != 4
                or any(type(item) is not int for item in geometry)
                or any(abs(item) > 100000 for item in geometry[:2])
                or any(not 64 <= item <= 2048 for item in geometry[2:])):
            return None
        frozen_geometry, before_frame = tuple(geometry), self._report.get("frames", 0)
        identity = uuid.uuid4().hex
        if not self.process.send({"kind": "probe_display", "id": identity,
                                  "geometry": list(frozen_geometry)}):
            return None
        self._display_commands[identity] = (list(frozen_geometry), before_frame)
        return identity

    def grabFramebuffer(self):
        if self._image.isNull():
            raise RuntimeError("Renderer snapshot is unavailable")
        return self._image.copy()

    def grab(self):
        return self.grabFramebuffer()

    def isVisible(self):
        return self.presentation is not None and self._presentation[0]

    @property
    def presentation(self):
        """Acknowledged visibility and click-through for the current active child."""
        if (self._shown and self._target == "desktop" and self.render_ready
                and not self._closing and not self.process.stopped):
            return self._presentation
        return None

    @property
    def presentation_pending(self):
        return self._presentation_request is not None or self._surface_request is not None

    @property
    def edit_mode(self):
        return self._edit_mode

    def set_presentation(self, *, visible, click_through, edit_mode=None, reset_bounds=False):
        edit_mode = self._edit_mode if edit_mode is None else edit_mode
        desired = visible, click_through, edit_mode
        if (self.presentation is None or self.presentation_pending or self._display_commands
                or any(type(value) is not bool for value in desired)
                or type(reset_bounds) is not bool or reset_bounds and not visible):
            return False
        identity = uuid.uuid4().hex
        if not self.process.send({"kind": "presentation", "id": identity,
                                  **dict(zip(PRESENTATION_FIELDS, desired)), "reset_bounds": reset_bounds}):
            return False
        self._presentation_request = identity, desired
        return True

    def set_caption(self, text):
        """Retain only the newest visual update while the child acknowledges one."""
        if self.presentation is None:
            return False
        self._caption_next = admit_caption(text)
        return True

    def _flush_caption(self):
        text = self._caption_next
        if (text is None or self._caption_pending is not None or self.presentation is None
                or self._display_commands or (text and time.monotonic() < self._caption_after)):
            return
        identity = uuid.uuid4().hex
        if self.process.send({"kind": "caption", "id": identity, "text": text}):
            self._caption_pending, self._caption_next = identity, None
            self._caption_after = time.monotonic() + .10

    def close(self):
        if not self._closing:
            self._closing = True
            self._stop_frame_notifier()
            self._display_commands.clear()
            self._clear_playback_commands()
            self._configure_commands.clear()
            self._motion_commands.clear()
            self._surface_request = None
            self._scene_image = QImage()
            self._presentation_request = None
            self._caption_pending = self._caption_next = None
            self._shown = False
            if not self.process.send({"kind": "close"}):
                self.process.cancel()
        if self.process.stopped:
            # Its final close proof may be queued after Qt stopped dispatching
            # timers. Admit that evidence before releasing the stopped owner.
            self._poll()
        else:
            self.timer.start()

    def shutdown(self, timeout=3.0):
        """Join after Qt exits; interactive close never waits on the child."""
        self.close()
        stopped = self.process.close(timeout=timeout)
        self._poll()
        return (stopped and self._closed and not self.resource_cleanup_error
                and all(self.shutdown_flags.get(key) is True for key in
                        ("window_closed", "sdk_owner_released", "snapshot_pins_released")))
