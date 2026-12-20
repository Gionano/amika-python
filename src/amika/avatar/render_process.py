"""Owned renderer children; Qt, native asset decoding and OpenGL stay there."""

import base64
from collections import deque
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
import gc
import json
import math
import multiprocessing as mp
import os
from pathlib import Path
import re
import secrets
import select
import socket
import struct
import threading
import time
import zlib

from amika.core.process_lifetime import ProcessLifetimeError, ensure_process_lifetime
from .scene_frames import (DEFAULT_SCENE_HEIGHT, DEFAULT_SCENE_WIDTH,
                           MAX_SCENE_HEIGHT, MAX_SCENE_WIDTH, SceneFrameBuffer,
                           next_scene_frame_ns, scene_tick_delay_ms)


MAX_REQUEST = 24 * 1024 * 1024
MAX_PACKET = 4 * 1024 * 1024
MAX_PNG = 2 * 1024 * 1024
MAX_WIDTH, MAX_HEIGHT = 512, 768
MAX_CONTROL = 16
PRESENTATION_FIELDS = ("visible", "click_through", "edit_mode")
HEARTBEAT_TIMEOUT = 3.0
FAILURES = frozenset({"cancelled", "timeout", "heartbeat_timeout", "worker_crash",
    "worker_protocol", "worker_failed", "invalid_snapshot", "native_render_failed",
    "invalid_texture", "cleanup_failed", "command_failed", "queue_full", "ownership_failed"})
FAILURES |= {"context_lost"}
FAILURES |= {"memory_exhausted"}
REPORT_KEYS = frozenset({"frames", "total_frames", "model_generation", "switch_failures",
    "switch_error_type", "resource_cleanup_error_type", "error_type", "device_pixel_ratio",
    "logical_size", "logical_position", "framebuffer", "alpha_buffer_bits", "capture_exclusion",
    "parameter_count", "part_count", "drawable_count", "expression_count", "motion_groups", "physics_output_count",
    "prepared_body_parameter_count", "samples", "full_animation_parity", "multi_monitor_dpi_verified",
    "alpha_samples", "framebuffer_image_size", "renderer_hidden", "renderer_visible"})
REPORT_KEYS |= {"snapshot_image_size", "snapshot_scaled"}
REPORT_KEYS |= {"renderer_backend", "core_version", "authored_evaluations",
    "device_playback_coupled", "bank_loaded", "comic_events", "playback_event_count", "rest_pose_evaluations",
    "playback_sample", "avatar_profile", "show_wings", "body_mode",
    "bank_comic_options", "bank_comic_options_configurable", "native_framing", "expression_state"}
REPORT_KEYS |= {"unique_rendered_frames", "render_elapsed_seconds", "unique_rendered_fps"}
REPORT_KEYS |= {"graphics_mode"}
REPORT_KEYS |= {"gl_vendor", "gl_renderer"}
REPORT_KEYS |= {"motion_event_count", "motion_callback_error_count", "virtual_parameter_count",
    "virtual_part_count", "virtual_state_sample"}


class RenderWireError(ValueError):
    def __init__(self, code="worker_protocol"):
        self.code = code
        super().__init__(code)


@dataclass(frozen=True)
class RendererEvent:
    kind: str
    payload: dict


def _encode(data, limit=MAX_PACKET):
    animation = type(data) is dict and data.get("kind") == "animation_events"
    if animation:
        from .animation_events import MAX_BATCH_BYTES
        limit = min(limit, MAX_BATCH_BYTES)
    try:
        raw = json.dumps(data, allow_nan=False, ensure_ascii=not animation,
            separators=(",", ":")).encode("utf-8")
    except (ValueError, TypeError, UnicodeError, RecursionError):
        raise RenderWireError() from None
    if not 1 <= len(raw) <= limit:
        raise RenderWireError()
    return struct.pack("!I", len(raw)) + raw


def _decode(raw):
    try:
        data = json.loads(raw, parse_constant=lambda _: (_ for _ in ()).throw(ValueError()))
    except (ValueError, UnicodeError, RecursionError):
        raise RenderWireError() from None
    if type(data) is not dict:
        raise RenderWireError()
    if data.get("kind") == "animation_events":
        from .animation_events import MAX_BATCH_BYTES
        if len(raw) > MAX_BATCH_BYTES:
            raise RenderWireError()
    return data


def _receive_packet(channel, *, timeout=20.0, limit=MAX_PACKET):
    """One framed packet, without requiring EOF on the duplex channel."""
    deadline = time.monotonic() + timeout
    data = bytearray()
    expected = 4
    while len(data) < expected:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise RenderWireError("timeout")
        channel.settimeout(min(0.05, remaining))
        try:
            chunk = channel.recv(min(65536, expected - len(data)))
        except socket.timeout:
            continue
        if not chunk:
            raise RenderWireError()
        data.extend(chunk)
        if expected == 4 and len(data) == 4:
            length = struct.unpack("!I", data)[0]
            if not 1 <= length <= limit:
                raise RenderWireError()
            expected += length
    return _decode(data[4:])


def _send_packet(channel, data, *, timeout=1.0, limit=MAX_PACKET):
    raw = memoryview(_encode(data, limit))
    deadline = time.monotonic() + timeout
    while raw:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise RenderWireError("timeout")
        channel.settimeout(min(0.05, remaining))
        try:
            sent = channel.send(raw[:65536])
        except socket.timeout:
            continue
        if sent == 0:
            raise RenderWireError()
        raw = raw[sent:]


class _PacketStream:
    def __init__(self):
        self.incoming = bytearray()
        self.outgoing = deque()
        self.offset = 0
        self.eof = False

    def retire_commands(self):
        """Drop unsent work after terminal proof, retaining framing and close."""
        retained = deque()
        for index, packet in enumerate(self.outgoing):
            if index == 0 and self.offset:
                # A partially sent frame must finish before a close frame.
                retained.append(packet)
            elif _decode(packet[4:]).get("command", {}).get("kind") == "close":
                retained.append(packet)
        self.outgoing = retained

    def pump(self, channel):
        channel.setblocking(False)
        reads, writes, _ = select.select([channel], [channel] if self.outgoing else [], [], 0.025)
        if writes:
            packet = self.outgoing[0]
            try:
                sent = channel.send(memoryview(packet)[self.offset:self.offset + 65536])
            except BlockingIOError:
                sent = 0
            self.offset += sent
            if self.offset == len(packet):
                self.outgoing.popleft()
                self.offset = 0
        if reads:
            try:
                chunk = channel.recv(65536)
            except BlockingIOError:
                chunk = None
            if chunk == b"":
                self.eof = True
            elif chunk:
                self.incoming.extend(chunk)
        packets = []
        while len(self.incoming) >= 4 and len(packets) < MAX_CONTROL:
            length = struct.unpack("!I", self.incoming[:4])[0]
            if not 1 <= length <= MAX_PACKET:
                raise RenderWireError()
            if len(self.incoming) < length + 4:
                break
            packets.append(_decode(self.incoming[4:length + 4]))
            del self.incoming[:length + 4]
        if (len(self.incoming) > MAX_PACKET + 4
                or (self.eof and self.incoming and len(packets) < MAX_CONTROL)):
            raise RenderWireError()
        return packets


def _identifier(value):
    if not isinstance(value, str) or re.fullmatch(r"[A-Za-z0-9_.:-]{1,64}", value) is None:
        raise RenderWireError()
    return value


def _geometry(value):
    if (not isinstance(value, (list, tuple)) or len(value) != 4
            or any(type(item) is not int for item in value)
            or any(abs(item) > 100000 for item in value[:2])
            or any(not 64 <= item <= 2048 for item in value[2:])):
        raise RenderWireError()
    return list(value)


def _command(data):
    if type(data) is not dict or not {"kind", "id"} <= data.keys():
        raise RenderWireError()
    kind, identity = data["kind"], _identifier(data["id"])
    allowed = {"kind", "id"}
    result = {"kind": kind, "id": identity}
    if kind in ("activate", "surface", "probe_display"):
        allowed.add("geometry")
        if "geometry" in data:
            result["geometry"] = _geometry(data["geometry"])
        elif kind == "probe_display":
            raise RenderWireError()
        if kind == "surface" or kind == "activate" and "target" in data:
            if data.get("target") not in ("scene", "desktop"):
                raise RenderWireError()
            allowed.add("target")
            result["target"] = data["target"]
    elif kind == "expression":
        allowed.add("expression")
        from .expression_map import expression_selection
        if "expression" not in data:
            raise RenderWireError()
        try:
            value = expression_selection(data["expression"])
        except ValueError:
            raise RenderWireError() from None
        result["expression"] = "neutral" if value is None else value
    elif kind == "playback":
        allowed.add("event")
        from .playback_events import event_to_wire, validate_playback_event
        try:
            result["event"] = event_to_wire(validate_playback_event(data.get("event")))
        except (ValueError, TypeError, KeyError):
            raise RenderWireError() from None
    elif kind == "configure":
        allowed.add("options")
        result["options"] = _overlay_options(data.get("options"))
    elif kind == "caption":
        from .caption_text import admit_caption
        allowed.add("text")
        try:
            result["text"] = admit_caption(data.get("text"))
        except ValueError:
            raise RenderWireError() from None
    elif kind == "presentation":
        allowed.update(PRESENTATION_FIELDS)
        for field in PRESENTATION_FIELDS:
            if type(data.get(field)) is not bool:
                raise RenderWireError()
            result[field] = data[field]
        if "reset_bounds" in data:
            allowed.add("reset_bounds")
            if type(data["reset_bounds"]) is not bool or data["reset_bounds"] and not data["visible"]:
                raise RenderWireError()
            result["reset_bounds"] = data["reset_bounds"]
    elif kind in ("motion_start", "motion_cancel"):
        from .animation_events import AnimationWireError, motion_cancel_options, motion_start_options
        try:
            options = {key: value for key, value in data.items() if key not in ("kind", "id")}
            result.update((motion_start_options if kind == "motion_start"
                           else motion_cancel_options)(options))
        except AnimationWireError:
            raise RenderWireError() from None
        allowed.update(result)
    elif kind == "scene_size":
        allowed.update(("width", "height"))
        width, height = data.get("width"), data.get("height")
        if (type(width) is not int or type(height) is not int
                or not 64 <= width <= MAX_SCENE_WIDTH or not 64 <= height <= MAX_SCENE_HEIGHT):
            raise RenderWireError()
        result["width"], result["height"] = width, height
    elif kind not in ("snapshot", "close", "probe_context_loss"):
        raise RenderWireError()
    if data.keys() - allowed:
        raise RenderWireError()
    return result


def _overlay_options(data):
    """Only admitted runtime controls; profile selection belongs to launch."""
    if type(data) is not dict or not data or data.keys() - {"show_wings", "body_mode"}:
        raise RenderWireError()
    if "show_wings" in data and type(data["show_wings"]) is not bool:
        raise RenderWireError()
    if "body_mode" in data and data["body_mode"] not in ("full", "half"):
        raise RenderWireError()
    return dict(data)


def _launch(data, token):
    """Pure launch DTO admission, before child filesystem/native work."""
    fields = {"token", "kind", "lease", "prototype_motion"}
    extended = {"renderer_selection", "model_session"}
    if (type(data) is not dict or set(data) not in (fields, fields | extended)
            or data["token"] != token or data["kind"] != "launch"
            or type(data["prototype_motion"]) is not bool):
        raise RenderWireError("invalid_snapshot")
    from .renderer_selection import renderer_selection
    try:
        selected = renderer_selection(data.get("renderer_selection"))
    except (ValueError, TypeError, KeyError):
        raise RenderWireError("invalid_snapshot") from None
    session = data.get("model_session", 1)
    if type(session) is not int or not 1 <= session <= 0x7fffffff:
        raise RenderWireError("invalid_snapshot")
    if (selected["backend"] == "native-core" and selected["bank_directory"] is not None
            and selected["bank"] is None):
        raise RenderWireError("invalid_snapshot")
    return selected, session


def _plain(data, depth=0):
    if depth > 8:
        raise RenderWireError()
    if data is None or type(data) is bool:
        return
    if type(data) in (int, float):
        if not math.isfinite(data) or abs(data) > 2**53:
            raise RenderWireError()
        return
    if isinstance(data, str):
        if len(data.encode("utf-8")) > 256 or "\\" in data or ":/" in data:
            raise RenderWireError()
        return
    if type(data) is list and len(data) <= 8192:
        for item in data:
            _plain(item, depth + 1)
        return
    if type(data) is dict and len(data) <= 8192:
        for key, value in data.items():
            if not isinstance(key, str):
                raise RenderWireError()
            _plain(key, depth + 1)
            _plain(value, depth + 1)
        return
    raise RenderWireError()


def _report(data, *, proof=False):
    if type(data) is not dict or data.keys() - REPORT_KEYS:
        raise RenderWireError()
    _plain({key: value for key, value in data.items() if key != "virtual_state_sample"})
    if len(_encode(data)) > 128 * 1024:
        raise RenderWireError()
    if type(data.get("frames")) is not int or data["frames"] < 0:
        raise RenderWireError()
    if "renderer_backend" in data and data["renderer_backend"] not in ("legacy", "native-core"):
        raise RenderWireError()
    if "graphics_mode" in data and data["graphics_mode"] not in ("system", "software"):
        raise RenderWireError()
    for field in ("core_version", "authored_evaluations", "comic_events", "playback_event_count",
            "rest_pose_evaluations", "unique_rendered_frames", "motion_event_count",
            "motion_callback_error_count", "virtual_parameter_count", "virtual_part_count", "part_count"):
        if field in data and (type(data[field]) is not int or data[field] < 0):
            raise RenderWireError()
    if (data.get("virtual_parameter_count", 0) > 8192
            or data.get("virtual_part_count", 0) > 16384 or data.get("part_count", 0) > 16384):
        raise RenderWireError()
    if (data.get("motion_event_count", 0) > 0x7fffffff
            or data.get("motion_callback_error_count", 0) > 0x7fffffff):
        raise RenderWireError()
    if "virtual_state_sample" in data:
        from .animation_events import AnimationWireError, virtual_state_sample
        try:
            virtual_state_sample(data["virtual_state_sample"])
        except AnimationWireError:
            raise RenderWireError() from None
    for field in ("render_elapsed_seconds", "unique_rendered_fps"):
        if field in data and (type(data[field]) not in (int, float) or data[field] < 0):
            raise RenderWireError()
    for field in ("device_playback_coupled", "bank_loaded", "bank_comic_options_configurable"):
        if field in data and type(data[field]) is not bool:
            raise RenderWireError()
    if "playback_sample" in data:
        sample = data["playback_sample"]
        if (type(sample) is not dict or set(sample) != {"speaking", "voice_position", "mouth_level"}
                or type(sample["speaking"]) is not bool
                or any(type(sample[field]) not in (int, float) for field in ("voice_position", "mouth_level"))
                or sample["voice_position"] < 0 or not 0 <= sample["mouth_level"] <= 1):
            raise RenderWireError()
    if proof:
        alpha = data.get("alpha_samples", {})
        if (data["frames"] <= 0 or data.get("error_type")
                or data.get("resource_cleanup_error_type") or type(alpha) is not dict
                or set(alpha) != {"zero", "opaque", "partial"}
                or any(type(value) is not int or not 0 <= value <= MAX_WIDTH * MAX_HEIGHT
                       for value in alpha.values())
                or alpha["zero"] == 0 or alpha["opaque"] + alpha["partial"] == 0):
            raise RenderWireError()
    return data


def validate_png(value):
    """Admit bounded, CRC-checked noninterlaced RGB/RGBA PNG scanlines."""
    if not isinstance(value, str) or len(value) > ((MAX_PNG + 2) // 3) * 4:
        raise RenderWireError()
    try:
        raw = base64.b64decode(value, validate=True)
    except ValueError:
        raise RenderWireError() from None
    if not 8 < len(raw) <= MAX_PNG or raw[:8] != b"\x89PNG\r\n\x1a\n":
        raise RenderWireError()
    offset, width, height, channels, ended = 8, 0, 0, 0, False
    compressed = bytearray()
    count = 0
    while offset < len(raw):
        count += 1
        if count > 1024 or offset + 12 > len(raw):
            raise RenderWireError()
        length = struct.unpack("!I", raw[offset:offset + 4])[0]
        kind = raw[offset + 4:offset + 8]
        end = offset + 12 + length
        if end > len(raw):
            raise RenderWireError()
        data = raw[offset + 8:offset + 8 + length]
        crc = struct.unpack("!I", raw[end - 4:end])[0]
        if zlib.crc32(kind + data) != crc:
            raise RenderWireError()
        if kind == b"IHDR":
            if count != 1 or length != 13:
                raise RenderWireError()
            width, height, depth, color, compression, filtering, interlace = struct.unpack("!IIBBBBB", data)
            if (not 1 <= width <= MAX_WIDTH or not 1 <= height <= MAX_HEIGHT
                    or depth != 8 or color not in (2, 6) or compression or filtering or interlace):
                raise RenderWireError()
            channels = 4 if color == 6 else 3
        elif kind == b"IDAT":
            if not width or ended:
                raise RenderWireError()
            compressed.extend(data)
        elif kind == b"IEND":
            if length or not width or not compressed or end != len(raw):
                raise RenderWireError()
            ended = True
        elif kind not in (b"pHYs", b"gAMA", b"cHRM", b"sRGB", b"sBIT"):
            raise RenderWireError()
        offset = end
    if not ended:
        raise RenderWireError()
    expected = (width * channels + 1) * height
    try:
        decoder = zlib.decompressobj()
        pixels = decoder.decompress(compressed, expected + 1)
    except zlib.error:
        raise RenderWireError() from None
    if (len(pixels) != expected or not decoder.eof or decoder.unused_data
            or decoder.unconsumed_tail or any(pixels[index] > 4
                for index in range(0, expected, width * channels + 1))):
        raise RenderWireError()
    return raw


def _event(data, token):
    if type(data) is not dict or set(data) != {"token", "kind", "payload"} or data["token"] != token:
        raise RenderWireError()
    kind, payload = data["kind"], data["payload"]
    if type(payload) is not dict:
        raise RenderWireError()
    if kind in ("ready", "snapshot"):
        allowed = {"report", "png", "expressions"} if kind == "ready" else {"report", "png", "id"}
        if payload.keys() - allowed or not {"report", "png"} <= payload.keys():
            raise RenderWireError()
        _report(payload["report"], proof=kind == "ready")
        validate_png(payload["png"])
        if kind == "ready":
            names = payload.get("expressions")
            if (not isinstance(names, list) or len(names) > 8192
                    or any(not isinstance(name, str) for name in names)
                    or len(set(names)) != len(names)):
                raise RenderWireError()
            for name in names:
                if not isinstance(name, str) or not name or len(name.encode("utf-8")) > 256:
                    raise RenderWireError()
        elif "id" in payload:
            _identifier(payload["id"])
    elif kind in ("activated", "surface_ack"):
        fields = {"report", "id", "before_frame"}
        target = payload.get("target", "desktop")
        if "target" in payload or kind == "surface_ack":
            fields.add("target")
        if target == "scene":
            fields.add("scene_sequence")
            sequence = payload.get("scene_sequence")
            if type(sequence) is not int or not 1 <= sequence < 1 << 53:
                raise RenderWireError()
        if target not in ("scene", "desktop") or set(payload) != fields:
            raise RenderWireError()
        _identifier(payload["id"])
        report = _report(payload["report"])
        if (type(payload["before_frame"]) is not int or payload["before_frame"] < 0
                or report["frames"] <= payload["before_frame"] or report.get("error_type")
                or report.get("resource_cleanup_error_type")
                or report.get("renderer_visible") is not (target == "desktop")
                or target == "scene" and report.get("renderer_hidden") is not True):
            raise RenderWireError()
    elif kind == "report":
        if set(payload) != {"report"}:
            raise RenderWireError()
        _report(payload["report"])
    elif kind in ("expression_ack", "configure_ack", "playback_ack"):
        fields = {"id", "accepted", "sequence"} if kind == "playback_ack" else {"id", "accepted"}
        if set(payload) != fields or type(payload["accepted"]) is not bool:
            raise RenderWireError()
        _identifier(payload["id"])
        if kind == "playback_ack" and (type(payload["sequence"]) is not int
                or not 1 <= payload["sequence"] <= 0x7fffffff):
            raise RenderWireError()
    elif kind == "presentation_ack":
        if (set(payload) != {"id", *PRESENTATION_FIELDS}
                or any(type(payload[key]) is not bool for key in PRESENTATION_FIELDS)):
            raise RenderWireError()
        _identifier(payload["id"])
    elif kind in ("caption_ack", "scene_size_ack"):
        if set(payload) != {"id"}:
            raise RenderWireError()
        _identifier(payload["id"])
    elif kind == "placement_changed":
        if set(payload) != {"geometry"}:
            raise RenderWireError()
        payload = {"geometry": _geometry(payload["geometry"])}
    elif kind in ("motion_start_ack", "motion_cancel_ack"):
        from .animation_events import AnimationWireError, motion_ack
        try:
            payload = motion_ack(payload, start=kind == "motion_start_ack")
        except AnimationWireError:
            raise RenderWireError() from None
    elif kind == "animation_events":
        from .animation_events import AnimationWireError, animation_batch
        try:
            payload = animation_batch(payload)
        except AnimationWireError:
            raise RenderWireError() from None
        _encode({"token": token, "kind": kind, "payload": payload})
    elif kind == "display_ack":
        if set(payload) != {"id", "report", "evidence"}:
            raise RenderWireError()
        _identifier(payload["id"])
        display_report = _report(payload["report"])
        if (display_report.get("error_type") or display_report.get("resource_cleanup_error_type")
                or display_report.get("renderer_visible") is not True):
            raise RenderWireError()
        _plain(payload["evidence"])
        from .display_probe import validate_display_evidence
        try:
            validate_display_evidence(payload["evidence"])
        except (ValueError, TypeError, KeyError):
            raise RenderWireError() from None
    elif kind == "closed":
        if set(payload) != {"window_closed", "sdk_owner_released", "snapshot_pins_released", "cleanup_error_type"}:
            raise RenderWireError()
        if any(type(payload[key]) is not bool for key in payload if key != "cleanup_error_type"):
            raise RenderWireError()
        if payload["cleanup_error_type"] is not None:
            _identifier(payload["cleanup_error_type"])
    elif kind == "failed":
        if set(payload) != {"code"} or payload["code"] not in FAILURES:
            raise RenderWireError()
    else:
        raise RenderWireError()
    return RendererEvent(kind, payload)


def _lease_wire(lease):
    from .file_worker import lease_to_wire
    data = lease_to_wire(lease)
    if "known_files" not in data or not data.get("manifest_json"):
        raise RenderWireError("invalid_snapshot")
    return data


def _validate_textures(lease):
    """Fully decode admitted private textures before the SDK can ignore failures.

    This runs only inside the isolated child, before its GUI loop starts. Files
    remain pinned by the snapshot context; decoder stalls/crashes are bounded by
    the parent's launch deadline and owned-process teardown.
    """
    from PySide6.QtGui import QImageReader
    from .snapshot import MAX_IMAGE_DIMENSION, MAX_IMAGE_PIXELS, MAX_TOTAL_TEXTURE_PIXELS, asset_names

    try:
        metadata = json.loads(lease.descriptor.model_json)
        names = metadata["FileReferences"]["Textures"]
        if type(names) is not list or not names:
            raise RenderWireError("invalid_texture")
        counts = {}
        for name in names:
            if not isinstance(name, str) or name not in asset_names(lease):
                raise RenderWireError("invalid_texture")
            counts[name] = counts.get(name, 0) + 1
        QImageReader.setAllocationLimit(256)
        total = 0
        for name, multiplicity in counts.items():
            reader = QImageReader(str(lease._directory / name))
            reader.setDecideFormatFromContent(True)
            reader.setAutoTransform(False)
            if bytes(reader.format()) not in (b"png", b"jpeg", b"jpg"):
                raise RenderWireError("invalid_texture")
            size = reader.size()
            if (not 1 <= size.width() <= MAX_IMAGE_DIMENSION
                    or not 1 <= size.height() <= MAX_IMAGE_DIMENSION
                    or size.width() * size.height() > MAX_IMAGE_PIXELS):
                raise RenderWireError("invalid_texture")
            total += size.width() * size.height() * multiplicity
            if total > MAX_TOTAL_TEXTURE_PIXELS:
                raise RenderWireError("invalid_texture")
            image = reader.read()
            if (image.isNull() or image.width() != size.width() or image.height() != size.height()
                    or image.sizeInBytes() > 256 * 1024 * 1024):
                raise RenderWireError("invalid_texture")
            del image, reader
    except RenderWireError:
        raise
    except MemoryError:
        raise
    except Exception:
        raise RenderWireError("invalid_texture") from None


class RendererProcess:
    """Nonblocking command/event facade around one private renderer process."""

    def __init__(self, lease, *, prototype_motion=False, timeout=20.0, worker_target=None,
                 renderer_selection=None, model_session=1, scene_frames=None):
        if (type(timeout) not in (int, float) or not math.isfinite(timeout)
                or not 0.1 <= timeout <= 120 or type(prototype_motion) is not bool):
            raise ValueError("Renderer launch options are invalid")
        if type(model_session) is not int or not 1 <= model_session <= 0x7fffffff:
            raise ValueError("Renderer model session is invalid")
        if scene_frames is not None and type(scene_frames) is not bool:
            raise ValueError("Invalid scene frame option")
        from .renderer_selection import renderer_selection as admit_selection
        self.renderer_selection = admit_selection(renderer_selection)
        self.model_session = model_session
        self._explicit_selection = renderer_selection is not None
        self._scene_capable = worker_target is None if scene_frames is None else scene_frames
        self._scene_frames = None
        self._scene_streaming = True
        self.cancelled = threading.Event()
        self.deadline = time.monotonic() + timeout
        self.token = secrets.token_hex(16)
        self._lock = threading.Lock()
        self._cleanup_lock = threading.Lock()
        self._close_lock = threading.Lock()
        self._close_requested = False
        self._commands = deque()
        self._events = deque()
        self._latest = {}
        self._sequence = 0
        self._process = None
        self._channels = []
        self._child_stopped = False
        self._natural_exitcode = None
        self._finished = False
        self._terminal_code = None
        self._terminal_observed = False
        self.thread = threading.Thread(target=self._control,
            args=(lease, prototype_motion, timeout, worker_target or _run_renderer),
            name="amika-avatar-render", daemon=False)
        self.thread.start()

    @property
    def stopped(self):
        return not self.thread.is_alive() and self._process is None and not self._channels

    def send(self, command):
        # Queue ownership is brief. Socket I/O and command encoding stay on
        # the controller outside this lock, so contention cannot drop a command.
        with self._lock:
            if self.cancelled.is_set() or self._finished or len(self._commands) >= MAX_CONTROL:
                return False
            try:
                value = dict(command)
                self._sequence += 1
                value.setdefault("id", str(self._sequence))
                value = _command(value)
                if self._terminal_observed and value["kind"] != "close":
                    return False
                if value.get("target") == "scene" and not self._scene_capable:
                    return False
                if (value["kind"] == "playback"
                        and value["event"]["model_session"] != self.model_session):
                    return False
                if value["kind"] in ("configure", "motion_start", "motion_cancel"):
                    if self.renderer_selection["backend"] != "native-core":
                        return False
                    if (value["kind"] in ("motion_start", "motion_cancel")
                            and value["model_session"] != self.model_session):
                        return False
                self._commands.append(value)
                if value["kind"] == "close":
                    self._close_requested = True
            except (RenderWireError, TypeError, ValueError):
                return False
            return True

    def poll(self):
        if not self._lock.acquire(blocking=False):
            return ()
        try:
            events = tuple(self._events) + tuple(self._latest.values())
            self._events.clear()
            self._latest.clear()
        finally:
            self._lock.release()
        if self.cancelled.is_set():
            events = tuple(event for event in events if event.kind in ("closed", "failed"))
        elif (getattr(self, "_finished", False) or self._terminal_code is not None
                or getattr(self, "_terminal_observed", False)
                or any(event.kind in ("closed", "failed") for event in events)):
            events = tuple(event for event in events if event.kind not in (
                "ready", "activated", "motion_start_ack", "motion_cancel_ack", "animation_events",
                "presentation_ack", "surface_ack", "caption_ack", "scene_size_ack", "placement_changed"))
        return events

    def scene_frame_source(self):
        """Hold the current mapping and its notification handle together."""
        if (self.cancelled.is_set() or self._terminal_observed
                or self._finished or self._close_requested):
            return None
        return self._scene_frames

    def read_scene_frame(self, after=0):
        frames = self.scene_frame_source()
        return frames.read(after) if frames is not None else None

    def set_scene_streaming(self, enabled):
        if type(enabled) is not bool:
            raise ValueError("Invalid scene streaming state.")
        self._scene_streaming = enabled

    def cancel(self):
        self.cancelled.set()

    def _publish(self, event):
        if self.cancelled.is_set() and event.kind not in ("closed", "failed"):
            return
        with self._lock:
            if event.kind == "report" or (event.kind == "snapshot" and "id" not in event.payload):
                self._latest[event.kind] = event
            elif event.kind in ("failed", "closed"):
                # Terminal proof has two reserved bounded slots even after a
                # consumer's ordered event queue overflows.
                if not any(item.kind == event.kind for item in self._events):
                    self._events.append(event)
            elif len(self._events) < MAX_CONTROL:
                self._events.append(event)
            else:
                raise RenderWireError("queue_full")

    def _release(self, timeout):
        from .file_worker import _stop_child
        deadline = time.monotonic() + max(0, timeout)
        if not self._cleanup_lock.acquire(timeout=max(0, deadline - time.monotonic())):
            return False
        try:
            process = self._process
            if process is not None:
                try:
                    if process.pid is None:
                        self._child_stopped = True
                    elif not self._child_stopped:
                        self._child_stopped, code = _stop_child(process, max(0, deadline - time.monotonic()))
                        if code is not None:
                            self._natural_exitcode = code
                    if self._child_stopped:
                        process.close()
                        self._process = None
                except Exception:
                    pass
            if self._process is None:
                self._scene_frames = None
            for channel in tuple(self._channels):
                try:
                    channel.close()
                    self._channels.remove(channel)
                except OSError:
                    pass
            return self._process is None and not self._channels
        finally:
            self._cleanup_lock.release()

    def _control(self, lease, prototype_motion, timeout, target):
        selection = self.renderer_selection
        automatic = target is _run_renderer and selection == {"backend": "legacy"}
        # One absolute launch budget covers both workers. Reserve part of it
        # for the CPU if a graphics driver hangs before producing a first frame.
        first_deadline = self.deadline - timeout / 2 if automatic else self.deadline
        code, detail, final, ready = self._attempt(
            lease, prototype_motion, timeout, target, selection, first_deadline)
        retry_software = False
        if automatic and not ready and code in ("native_render_failed", "context_lost", "worker_crash", "timeout"):
            # The previous attempt has reaped the child and released its mapping.
            # Admit a replacement in the same critical section as send(close).
            with self._lock:
                retry_software = not (self._close_requested or self.cancelled.is_set()
                                      or time.monotonic() >= self.deadline)
                if retry_software:
                    self._events.clear()
                    self._latest.clear()
                    self._terminal_code = None
                    self._terminal_observed = False
        if retry_software:
            self._natural_exitcode = None
            self._child_stopped = False
            self.token = secrets.token_hex(16)
            code, detail, final, _ = self._attempt(lease, prototype_motion, timeout, target,
                {"backend": "legacy", "graphics": "software"}, self.deadline)
        if self.cancelled.is_set():
            code = "cancelled"
        self._terminal_code = code
        self._finished = True
        if code:
            payload = {"code": code}
            if detail is not None and detail != code:
                payload["native_failure_code"] = detail
            self._publish(RendererEvent("failed", payload))
        if final is not None:
            self._publish(final)

    def _attempt(self, lease, prototype_motion, timeout, target, selection, startup_deadline):
        code, final = "worker_failed", None
        child_failure, terminal_at = None, None
        ready = False
        active = False
        event_sequence = event_generation = motion_generation = scene_sequence = 0
        pending = {}
        try:
            wire = _lease_wire(lease)
            launch = {"token": self.token, "kind": "launch", "lease": wire,
                      "prototype_motion": prototype_motion}
            if self._explicit_selection or self.model_session != 1 or selection.get("graphics"):
                launch.update(renderer_selection=selection, model_session=self.model_session)
            packet = _encode(launch, MAX_REQUEST)
            if self.cancelled.is_set():
                raise RenderWireError("cancelled")
            if time.monotonic() >= startup_deadline:
                raise RenderWireError("timeout")
            ensure_process_lifetime()
            parent, child = socket.socketpair()
            self._channels.extend((parent, child))
            context = mp.get_context("spawn")
            arguments = (child, self.token)
            if self._scene_capable:
                self._scene_frames = SceneFrameBuffer(context, self.model_session)
                arguments += (self._scene_frames,)
            process = context.Process(target=target, args=arguments, name="amika-native-avatar", daemon=True)
            self._process = process
            if self.cancelled.is_set() or self._close_requested and selection.get("graphics") == "software":
                raise RenderWireError("cancelled")
            process.start()
            child.close()
            self._channels.remove(child)
            stream = _PacketStream()
            stream.outgoing.append(packet)
            heartbeat = time.monotonic()
            closed_at = None
            while True:
                now = time.monotonic()
                if self.cancelled.is_set():
                    raise RenderWireError("cancelled")
                if child_failure is None and not ready and now >= startup_deadline:
                    raise RenderWireError("timeout")
                if child_failure is None and ready and now - heartbeat > HEARTBEAT_TIMEOUT:
                    raise RenderWireError("heartbeat_timeout")
                if any(now >= item[1] for item in pending.values()):
                    raise RenderWireError("timeout")
                if terminal_at is not None and now - terminal_at >= 2:
                    raise RenderWireError("cleanup_failed")
                if self._scene_frames is not None and self._scene_frames.streaming != self._scene_streaming:
                    self._scene_frames.set_streaming(self._scene_streaming)
                slots = MAX_CONTROL - max(len(stream.outgoing), len(pending))
                with self._lock:
                    commands = [self._commands.popleft() for _ in range(min(slots, len(self._commands)))]
                for command in commands:
                    kind = command["kind"]
                    if (child_failure is not None or final is not None) and kind != "close":
                        continue
                    identity = command["id"]
                    if identity in pending:
                        raise RenderWireError()
                    context = None
                    if kind == "playback":
                        context = command["event"]["sequence"]
                    elif kind in ("motion_start", "motion_cancel"):
                        context = {key: command[key] for key in ("model_session", "track", "generation")
                                   if key in command}
                    elif kind == "presentation":
                        context = tuple(command[field] for field in PRESENTATION_FIELDS)
                    elif kind in ("activate", "surface"):
                        context = command.get("target")
                    pending[identity] = (kind, now + min(5, timeout), context)
                    stream.outgoing.append(_encode({"token": self.token, "command": command}))
                for data in stream.pump(parent):
                    event = _event(data, self.token)
                    heartbeat = time.monotonic()
                    if event.kind == "failed":
                        self._terminal_observed = True
                        stream.retire_commands()
                        if child_failure is None:
                            child_failure = event.payload["code"]
                            terminal_at = time.monotonic()
                            self._terminal_code = child_failure
                            pending.clear()
                        continue
                    if event.kind == "closed":
                        self._terminal_observed = True
                        stream.retire_commands()
                        final, closed_at = event, time.monotonic()
                        terminal_at = terminal_at if terminal_at is not None else closed_at
                        pending.clear()
                        continue
                    if child_failure is not None or final is not None:
                        continue
                    if event.kind == "ready":
                        if ready:
                            raise RenderWireError()
                        if (event.payload["report"].get("renderer_backend", "legacy")
                                != self.renderer_selection["backend"]):
                            raise RenderWireError()
                        if (selection.get("graphics") == "software"
                                and event.payload["report"].get("graphics_mode") != "software"):
                            raise RenderWireError()
                        if self.renderer_selection["backend"] == "native-core":
                            generation = event.payload["report"].get("model_generation")
                            if type(generation) is not int or generation != self.model_session:
                                raise RenderWireError()
                        ready = True
                    elif event.kind in ("activated", "surface_ack", "expression_ack", "configure_ack",
                                        "playback_ack", "display_ack", "motion_start_ack",
                                        "motion_cancel_ack", "presentation_ack", "caption_ack",
                                        "scene_size_ack") or (
                            event.kind == "snapshot" and "id" in event.payload):
                        identity = event.payload["id"]
                        expected = {"activated": "activate", "surface_ack": "surface", "expression_ack": "expression",
                                    "configure_ack": "configure", "playback_ack": "playback",
                                    "display_ack": "probe_display",
                                    "motion_start_ack": "motion_start",
                                    "motion_cancel_ack": "motion_cancel",
                                    "presentation_ack": "presentation",
                                    "caption_ack": "caption",
                                    "scene_size_ack": "scene_size",
                                    "snapshot": "snapshot"}[event.kind]
                        request = pending.pop(identity, None)
                        if request is None or request[0] != expected or not ready:
                            raise RenderWireError()
                        if event.kind == "playback_ack" and event.payload["sequence"] != request[2]:
                            raise RenderWireError()
                        if event.kind == "presentation_ack" and (not active or request[2] !=
                                tuple(event.payload[field] for field in PRESENTATION_FIELDS)):
                            raise RenderWireError()
                        if event.kind == "caption_ack" and not active:
                            raise RenderWireError()
                        if event.kind in ("activated", "surface_ack"):
                            if (event.payload.get("target") != request[2]
                                    or event.kind == "surface_ack" and not active):
                                raise RenderWireError()
                            if request[2] == "scene":
                                if self._scene_frames is None or event.payload["scene_sequence"] <= scene_sequence:
                                    raise RenderWireError()
                                scene_sequence = event.payload["scene_sequence"]
                            active = True
                        elif event.kind in ("motion_start_ack", "motion_cancel_ack"):
                            if (event.payload["model_session"] != self.model_session
                                    or event.payload["track"] != request[2]["track"]
                                    or event.payload["accepted"] and not active
                                    or event.kind == "motion_cancel_ack"
                                    and event.payload["generation"] != request[2]["generation"]):
                                raise RenderWireError()
                            if event.kind == "motion_start_ack" and event.payload["accepted"]:
                                if event.payload["generation"] <= motion_generation:
                                    raise RenderWireError()
                                motion_generation = event.payload["generation"]
                    elif event.kind == "animation_events":
                        if (not ready or not active or self.renderer_selection["backend"] != "native-core"
                                or event.payload["model_session"] != self.model_session
                                or event.payload["sequence"] != event_sequence + 1
                                or event.payload["frame_generation"] <= event_generation):
                            raise RenderWireError()
                        event_sequence = event.payload["sequence"]
                        event_generation = event.payload["frame_generation"]
                    elif event.kind == "placement_changed" and not active:
                        raise RenderWireError()
                    self._publish(event)
                if stream.eof and not stream.incoming:
                    if final is None:
                        raise RenderWireError("cleanup_failed" if child_failure else "worker_protocol")
                    break
                if not process.is_alive():
                    if process.exitcode != 0:
                        raise RenderWireError("worker_crash")
                    if final is not None:
                        break
                if closed_at is not None and time.monotonic() - closed_at > 2:
                    raise RenderWireError("cleanup_failed")
            while process.is_alive():
                if time.monotonic() - closed_at > 2:
                    raise RenderWireError("cleanup_failed")
                self.cancelled.wait(0.01)
            if process.exitcode != 0:
                raise RenderWireError("worker_crash")
            if not all(final.payload[key] for key in ("window_closed", "sdk_owner_released", "snapshot_pins_released")) or final.payload["cleanup_error_type"]:
                raise RenderWireError("cleanup_failed")
            code = child_failure
        except RenderWireError as error:
            code = error.code
        except ProcessLifetimeError as error:
            code = error.code
        except Exception:
            code = "worker_failed"
        finally:
            if not self._release(0.6):
                code = "cleanup_failed"
            elif code in ("worker_failed", "worker_protocol") and self._natural_exitcode not in (None, 0):
                code = "worker_crash"
            if self.cancelled.is_set():
                code = "cancelled"
        return code, child_failure, final, ready

    def close(self, timeout=3.0):
        deadline = time.monotonic() + max(0, timeout)
        if not self._close_lock.acquire(timeout=max(0, deadline - time.monotonic())):
            return False
        try:
            if not self._finished and not self.cancelled.is_set() and not self._close_requested:
                if self.send({"kind": "close", "id": "__close__"}):
                    self._close_requested = True
                else:
                    self.cancel()
            self.thread.join(max(0, deadline - time.monotonic()))
            if self.thread.is_alive():
                self.cancel()
                return False
            return self._release(max(0, deadline - time.monotonic())) and self.stopped
        finally:
            self._close_lock.release()


class _ChildTransport:
    def __init__(self, channel, token):
        self.channel, self.token = channel, token
        self.commands = deque()
        self.controls = deque()
        self.latest = {}
        self.lock = threading.Lock()
        self.failed = threading.Event()
        self.error_code = "worker_protocol"
        self.finish = threading.Event()
        self.thread = threading.Thread(target=self._run, name="amika-render-ipc", daemon=True)
        self.thread.start()

    def emit(self, kind, payload):
        packet = {"token": self.token, "kind": kind, "payload": payload}
        with self.lock:
            if kind == "report" or (kind == "snapshot" and "id" not in payload):
                self.latest[kind] = packet
            elif kind in ("failed", "closed"):
                if not any(item["kind"] == kind for item in self.controls):
                    self.controls.append(packet)
            elif len(self.controls) < MAX_CONTROL:
                self.controls.append(packet)
            else:
                self.error_code = "queue_full"
                self.failed.set()

    def take(self):
        with self.lock:
            commands = tuple(self.commands)
            self.commands.clear()
        return commands

    def _run(self):
        stream = _PacketStream()
        try:
            while True:
                outgoing = []
                with self.lock:
                    while self.controls and len(stream.outgoing) < MAX_CONTROL:
                        outgoing.append(self.controls.popleft())
                        if len(stream.outgoing) + len(outgoing) >= MAX_CONTROL:
                            break
                    if len(stream.outgoing) < MAX_CONTROL and self.latest:
                        _, packet = self.latest.popitem()
                        if len(stream.outgoing) + len(outgoing) < MAX_CONTROL:
                            outgoing.append(packet)
                        else:
                            self.latest[packet["kind"]] = packet
                    done = self.finish.is_set() and not self.controls and not self.latest and not stream.outgoing and not outgoing
                stream.outgoing.extend(_encode(packet) for packet in outgoing)
                if done:
                    self.channel.shutdown(socket.SHUT_WR)
                    return
                for data in stream.pump(self.channel):
                    if set(data) != {"token", "command"} or data["token"] != self.token:
                        raise RenderWireError()
                    command = _command(data["command"])
                    with self.lock:
                        if len(self.commands) >= MAX_CONTROL:
                            raise RenderWireError("queue_full")
                        self.commands.append(command)
                if stream.eof:
                    raise RenderWireError()
        except RenderWireError as error:
            self.error_code = error.code
            self.failed.set()
        except Exception:
            self.failed.set()


@contextmanager
def _frame_collection(backend):
    """Tune finite collection frequency only in the admitted Core child.

    Primitive geometry tuples are released by reference counting. Automatic
    cyclic collection remains enabled as configured; other generations retain
    their original thresholds, and cleanup restores the process configuration.
    """
    if backend != "native-core":
        yield
        return
    original = gc.get_threshold()
    try:
        if original[0] != 0:
            gc.set_threshold(max(original[0], 100_000), original[1], original[2])
        yield
    finally:
        gc.set_threshold(*original)


def _snapshot_alpha(image):
    """Read alpha from an owned bounded Qt value without per-pixel wrappers."""
    import numpy as np
    from PySide6.QtGui import QImage
    width, height = image.width(), image.height()
    if image.isNull() or not 1 <= width <= MAX_WIDTH or not 1 <= height <= MAX_HEIGHT:
        raise RenderWireError("native_render_failed")
    rgba = image.convertToFormat(QImage.Format.Format_RGBA8888)
    stride = rgba.bytesPerLine()
    data = bytes(rgba.constBits())
    if not width * 4 <= stride <= MAX_WIDTH * 4 or len(data) != height * stride:
        raise RenderWireError("native_render_failed")
    rows = np.frombuffer(data, dtype=np.uint8).reshape(height, stride)
    alpha = rows[:, :width * 4].reshape(height, width, 4)[::8, ::8, 3]
    zero, opaque = int(np.count_nonzero(alpha == 0)), int(np.count_nonzero(alpha == 255))
    return {"zero": zero, "opaque": opaque, "partial": int(alpha.size) - zero - opaque}


def _apply_presentation(overlay, visible, click_through, edit_mode):
    from PySide6.QtCore import Qt

    editing = visible and edit_mode
    overlay.set_edit_mode(editing)
    transparent = not visible or click_through and not editing
    overlay.setWindowOpacity(1 if visible else 0)
    # Apply the platform flag on the existing QWindow. Changing QWidget flags
    # can hide or recreate the native window and invalidate its GL context.
    overlay.windowHandle().setFlag(Qt.WindowType.WindowTransparentForInput, transparent)
    overlay.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, transparent)


def _publish_scene_image(image, frames, *, first):
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QImage

    if image.isNull():
        raise RenderWireError("native_render_failed")
    if image.width() > MAX_SCENE_WIDTH or image.height() > MAX_SCENE_HEIGHT:
        image = image.scaled(MAX_SCENE_WIDTH, MAX_SCENE_HEIGHT, Qt.AspectRatioMode.KeepAspectRatio,
                             Qt.TransformationMode.SmoothTransformation)
    rgba = image.convertToFormat(QImage.Format.Format_RGBA8888)
    width, height = rgba.width(), rgba.height()
    if rgba.isNull() or rgba.bytesPerLine() != width * 4:
        raise RenderWireError("native_render_failed")
    pixels = rgba.constBits()
    if first:
        import numpy as np
        alpha = np.frombuffer(pixels, dtype=np.uint8).reshape(height, width, 4)[::8, ::8, 3]
        if not np.any(alpha) or not np.any(alpha == 0):
            return 0
    return frames.publish(width, height, pixels)


def _run_renderer(channel, token, scene_frames=None):
    """Spawn entry: every Qt, image codec, SDK and OpenGL import occurs here."""
    transport, overlay, display_check = None, None, None
    cleanup_error, pins_released = None, True
    force_exit = False
    failed_code = None
    bank_pins = ExitStack()
    collection_scope = ExitStack()
    try:
        data = _receive_packet(channel, limit=MAX_REQUEST)
        selection, model_session = _launch(data, token)
        if scene_frames is not None and scene_frames.model_session != model_session:
            raise RenderWireError("invalid_snapshot")
        collection_scope.enter_context(_frame_collection(selection["backend"]))
        from .file_worker import lease_from_wire
        from .snapshot import SnapshotLease, pin_snapshot
        lease = lease_from_wire(data["lease"])
        if not isinstance(lease, SnapshotLease) or not lease.manifest_json:
            raise RenderWireError("invalid_snapshot")
        transport = _ChildTransport(channel, token)
        pin_context = pin_snapshot(lease, writable_ancestors=True)
        try:
            pin_context.__enter__()
        except OSError:
            # Entry can be failing while unwinding a prior read/directory
            # handle. Process exit reclaims it; graceful close is unconfirmed.
            pins_released = False
            cleanup_error = "SnapshotCleanupError"
            raise
        pins_released = False
        try:
            graphics_mode = selection.get("graphics", "system")
            if graphics_mode == "software":
                from .software_gl import use_software_opengl
                try:
                    collection_scope.enter_context(use_software_opengl(lease._cache_root))
                except (OSError, RuntimeError, ValueError) as error:
                    raise RenderWireError("native_render_failed") from error
            _validate_textures(lease)
            from PySide6.QtCore import QByteArray, QBuffer, QIODevice, QTimer, Qt
            from PySide6.QtWidgets import QApplication, QWidget

            app = QApplication(["amika-native-renderer"])
            app.setQuitOnLastWindowClosed(False)
            if selection["backend"] == "native-core":
                from .core_window import CoreAvatarOverlay
                bank = None
                if selection["bank"] is not None:
                    from .bank_assets import bank_selection_from_wire, pin_bank_assets
                    try:
                        bank = bank_pins.enter_context(pin_bank_assets(
                            bank_selection_from_wire(selection["bank"])))
                    except OSError:
                        cleanup_error = "BankCleanupError"
                        raise
                try:
                    overlay = CoreAvatarOverlay(lease, dll=Path(selection["core_dll"]),
                        sha256=selection["core_sha256"], shaders=Path(selection["shader_dir"]),
                        bank_bundle=None if bank is None else bank.bundle,
                        symbol_sources=None if bank is None else bank.svg_sources,
                        model_session=model_session, prototype_motion=data["prototype_motion"],
                        framing_options=selection["framing"])
                except OSError:
                    cleanup_error = "NativeCleanupError"
                    raise
            else:
                from .overlay import AvatarOverlay
                from .physics import PreparedModel
                overlay = AvatarOverlay(PreparedModel(lease.descriptor, lease.body_parameters),
                    model_session=model_session, prototype_motion=data["prototype_motion"])
            overlay.setWindowOpacity(0)
            overlay.setWindowFlag(Qt.WindowType.WindowTransparentForInput, True)
            overlay.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
            overlay.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
            state = {"ready": False, "active": False, "activation": None,
                     "report_at": 0.0, "image_at": 0.0, "finishing": False,
                     "context_probe_host": None, "display_id": None,
                     "activation_acknowledged": False, "visible": False,
                     "target": None, "desktop_geometry": None,
                     "scene_size": (DEFAULT_SCENE_WIDTH, DEFAULT_SCENE_HEIGHT)}
            scene_due_ns = None
            cpu_resolution = None
            if graphics_mode == "software":
                from .software_gl import SoftwareSceneResolution
                cpu_resolution = SoftwareSceneResolution()
            from .animation_events import ActiveAnimationRelay
            animation_relay = ActiveAnimationRelay(model_session)

            def report():
                value = {key: value for key, value in overlay.report().items() if key in REPORT_KEYS}
                visible = state["visible"] and overlay.isVisible()
                value.update(logical_position=[overlay.x(), overlay.y()],
                             renderer_hidden=not visible, renderer_visible=visible,
                             graphics_mode=graphics_mode)
                return value

            def image_snapshot():
                image = overlay.grabFramebuffer()
                if image.isNull():
                    raise RenderWireError("native_render_failed")
                physical_size = [image.width(), image.height()]
                scaled = image.width() > MAX_WIDTH or image.height() > MAX_HEIGHT
                if scaled:
                    image = image.scaled(MAX_WIDTH, MAX_HEIGHT, Qt.AspectRatioMode.KeepAspectRatio,
                                         Qt.TransformationMode.FastTransformation)
                alpha_samples = _snapshot_alpha(image)
                render = report()
                render["framebuffer_image_size"] = physical_size
                render["snapshot_image_size"] = [image.width(), image.height()]
                render["snapshot_scaled"] = scaled
                render["alpha_samples"] = alpha_samples
                buffer = QBuffer()
                buffer.setData(QByteArray())
                buffer.open(QIODevice.OpenModeFlag.WriteOnly)
                if not image.save(buffer, "PNG"):
                    raise RenderWireError("native_render_failed")
                png = base64.b64encode(bytes(buffer.data())).decode("ascii")
                validate_png(png)
                return {"report": render, "png": png}

            def finish(code=None):
                nonlocal failed_code
                if state["finishing"]:
                    return
                state["finishing"] = True
                failed_code = code
                app.quit()

            def renderer_failed(code):
                if code == "context_lost":
                    finish("context_lost")
                elif overlay.render_error == "memory_exhausted":
                    finish("memory_exhausted")
                else:
                    finish("native_render_failed")

            overlay.failed.connect(renderer_failed)
            overlay.closed.connect(lambda: finish())

            def resize_scene():
                # These are physical framebuffer dimensions; the chat widget
                # still scales the portrait to the same logical bounds.
                width, height = cpu_resolution.size if cpu_resolution else state["scene_size"]
                ratio = overlay.devicePixelRatioF()
                overlay.resize(round(width / ratio), round(height / ratio))

            def present(command):
                target = command.get("target", "desktop")
                if (state["activation"] is not None or target == "scene" and scene_frames is None
                        or command["kind"] == "surface" and not state["activation_acknowledged"]):
                    raise RenderWireError("command_failed")
                state["activation"] = (command, overlay.frame_count)
                state["active"] = True
                if target != state["target"]:
                    # Keep the desktop timer asleep while a chat scene is
                    # minimized, even though no scene frames are requested.
                    overlay.set_scene_clock(target == "scene")
                if target == "scene":
                    if state["target"] != "scene":
                        state["desktop_geometry"] = command.get("geometry") or (
                            overlay.x(), overlay.y(), overlay.width(), overlay.height())
                    state["visible"] = False
                    _apply_presentation(overlay, False, True, False)
                    # The conversation uses the same portrait proportions as the
                    # reference and has its own resolution independent of desktop zoom.
                    resize_scene()
                else:
                    bounds = command.get("geometry")
                    if bounds is None and state["target"] == "scene":
                        bounds = state["desktop_geometry"]
                    if bounds is not None:
                        overlay.setGeometry(*bounds)
                    _apply_presentation(overlay, True, False, False)
                    state["visible"] = True
                    overlay.raise_()
                state["target"] = target
                overlay.update()

            def placement_changed():
                if not state["finishing"] and state["activation_acknowledged"] and state["visible"]:
                    geometry = [overlay.x(), overlay.y(), overlay.width(), overlay.height()]
                    try:
                        bounds = _geometry(geometry)
                    except RenderWireError:
                        return
                    transport.emit("placement_changed", {"geometry": bounds})

            if hasattr(overlay, "drag_finished"):
                overlay.drag_finished.connect(placement_changed)

            def animation_events(payload):
                if state["finishing"] or transport.failed.is_set():
                    return
                from .animation_events import AnimationWireError
                try:
                    # Hidden candidates may evaluate authored idle tracks, but
                    # their events cannot escape before activation is proven.
                    value = animation_relay.forward(payload,
                        active=bool(state["active"] and state["activation_acknowledged"]))
                    if value is not None:
                        transport.emit("animation_events", value)
                except (AnimationWireError, TypeError, ValueError):
                    finish("worker_protocol")

            if selection["backend"] == "native-core":
                signal = getattr(overlay, "animation_events", None)
                if signal is not None:
                    signal.connect(animation_events)

            def tick():
                nonlocal display_check, scene_due_ns
                if state["finishing"]:
                    return
                try:
                    if transport.failed.is_set():
                        finish(getattr(transport, "error_code", "worker_protocol"))
                        return
                    if overlay._owns_sdk and not overlay.check_context():
                        finish("context_lost")
                        return
                    if overlay.render_error or overlay.resource_cleanup_error:
                        finish("memory_exhausted" if overlay.render_error == "memory_exhausted"
                               else "native_render_failed")
                        return
                    for command in transport.take():
                        kind, identity = command["kind"], command["id"]
                        if kind == "close":
                            finish()
                            return
                        if not state["ready"]:
                            raise RenderWireError("command_failed")
                        if display_check is not None:
                            raise RenderWireError("command_failed")
                        if kind in ("activate", "surface"):
                            present(command)
                        elif kind == "presentation":
                            if not state["activation_acknowledged"] or state["target"] != "desktop":
                                raise RenderWireError("command_failed")
                            applied = {field: command[field] for field in PRESENTATION_FIELDS}
                            _apply_presentation(overlay, **applied)
                            state["visible"] = applied["visible"]
                            if command.get("reset_bounds"):
                                overlay.reset_bounds()
                            transport.emit("presentation_ack", {"id": identity, **applied})
                        elif kind == "caption":
                            if not state["activation_acknowledged"]:
                                raise RenderWireError("command_failed")
                            overlay.set_caption(command["text"])
                            transport.emit("caption_ack", {"id": identity})
                        elif kind == "scene_size":
                            state["scene_size"] = (command["width"], command["height"])
                            if state["target"] == "scene" and not cpu_resolution:
                                resize_scene()
                                overlay.update()
                            transport.emit("scene_size_ack", {"id": identity})
                        elif kind == "expression":
                            accepted = True
                            try:
                                overlay.set_expression(command["expression"])
                            except (ValueError, RuntimeError):
                                accepted = False
                            transport.emit("expression_ack", {"id": identity, "accepted": accepted})
                        elif kind == "playback":
                            accepted = overlay.handle_playback_event(command["event"])
                            transport.emit("playback_ack", {"id": identity, "accepted": accepted,
                                "sequence": command["event"]["sequence"]})
                        elif kind == "configure":
                            accepted = False
                            if selection["backend"] == "native-core":
                                try:
                                    overlay.configure_overlay(**command["options"])
                                    accepted = True
                                except (ValueError, RuntimeError):
                                    pass
                            transport.emit("configure_ack", {"id": identity, "accepted": accepted})
                        elif kind in ("motion_start", "motion_cancel"):
                            from .animation_events import motion_ack
                            accepted = False
                            generation = command.get("generation")
                            if (selection["backend"] == "native-core"
                                    and command["model_session"] == model_session
                                    and state["activation_acknowledged"]):
                                try:
                                    if kind == "motion_start":
                                        token = overlay.start_motion(command["group"], command["index"],
                                            track=command["track"], loop=command["loop"],
                                            weight=command["weight"])
                                        generation = token.generation
                                        accepted = True
                                    else:
                                        accepted = overlay.cancel_motion(command["track"],
                                            command["generation"], fade_out=command["fade_out"]) is True
                                except (ValueError, RuntimeError):
                                    pass
                            payload = motion_ack({"id": identity, "accepted": accepted,
                                "model_session": model_session, "track": command["track"],
                                "generation": generation}, start=kind == "motion_start")
                            transport.emit(kind + "_ack", payload)
                        elif kind == "snapshot":
                            value = image_snapshot()
                            value["id"] = identity
                            transport.emit("snapshot", value)
                        elif kind == "probe_context_loss":
                            if not state["active"]:
                                raise RenderWireError("command_failed")
                            # A controlled Qt reparent destroys this widget's
                            # actual GL context. It does not reset the GPU or
                            # affect other applications' windows or devices.
                            host = QWidget()
                            host.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
                            state["context_probe_host"] = host
                            overlay.setParent(host)
                            if overlay.render_error != "context_lost":
                                finish("command_failed")
                            return
                        elif kind == "probe_display":
                            if not state["active"] or state["target"] != "desktop":
                                raise RenderWireError("command_failed")
                            from .display_probe import NativeDisplayCheck
                            display_check = NativeDisplayCheck(overlay, command["geometry"])
                            state["display_id"] = identity
                    if display_check is not None and display_check.poll():
                        if display_check.evidence["error_code"] == "display_cleanup_failed":
                            overlay.resource_cleanup_error = "DisplayProbeCleanupError"
                            finish("cleanup_failed")
                            return
                        transport.emit("display_ack", {"id": state["display_id"],
                            "report": report(), "evidence": display_check.evidence})
                        display_check = None
                        state["display_id"] = None
                    now = time.monotonic()
                    if overlay.frame_count > 0 and not state["ready"]:
                        value = image_snapshot()
                        alpha = value["report"]["alpha_samples"]
                        if not alpha["zero"] or not (alpha["opaque"] or alpha["partial"]):
                            raise RenderWireError("native_render_failed")
                        _report(value["report"], proof=True)
                        value["expressions"] = (list(overlay.expression_names())
                            if selection["backend"] == "native-core"
                            else list(overlay.model.native.GetExpressions()))
                        transport.emit("ready", value)
                        state["ready"] = True
                        state["image_at"] = now
                    activation = state["activation"]
                    stage = state["target"] == "scene"
                    sequence = 0
                    stream = stage and (activation is not None or scene_frames.streaming)
                    started_ns = time.perf_counter_ns()
                    if stream != (scene_due_ns is not None):
                        if cpu_resolution:
                            cpu_resolution.reset_window()
                        scene_due_ns = started_ns if stream else None
                    if scene_due_ns is not None and started_ns >= scene_due_ns:
                        scene_due_ns = next_scene_frame_ns(scene_due_ns, started_ns)
                        image = overlay.grab_scene_frame()
                        if activation is None or overlay.frame_count > activation[1]:
                            sequence = _publish_scene_image(image, scene_frames, first=activation is not None)
                        if (cpu_resolution and sequence and activation is None
                                and cpu_resolution.frame_completed(started_ns, time.perf_counter_ns())):
                            resize_scene()
                    if (activation is not None and overlay.frame_count > activation[1] and overlay.isVisible()
                            and (not stage or sequence)):
                        request, before = activation
                        ack = {"id": request["id"], "before_frame": before, "report": report()}
                        if "target" in request:
                            ack["target"] = request["target"]
                        if stage:
                            ack["scene_sequence"] = sequence
                        transport.emit("activated" if request["kind"] == "activate" else "surface_ack", ack)
                        state["activation"] = None
                        state["activation_acknowledged"] = True
                    if now - state["report_at"] >= 0.1:
                        transport.emit("report", {"report": report()})
                        state["report_at"] = now
                    if state["ready"] and not stage and now - state["image_at"] >= 0.5:
                        transport.emit("snapshot", image_snapshot())
                        state["image_at"] = now
                except RenderWireError as error:
                    finish(error.code)
                except MemoryError:
                    finish("memory_exhausted")
                except Exception:
                    finish("native_render_failed")
                finally:
                    if not state["finishing"]:
                        timer.start(scene_tick_delay_ms(scene_due_ns, time.perf_counter_ns()))

            timer = QTimer()
            timer.setSingleShot(True)
            timer.setTimerType(Qt.TimerType.PreciseTimer)
            timer.timeout.connect(tick)
            timer.start(20)
            overlay.show()
            if not state["finishing"]:
                # Some Windows GL drivers never initialize a QOpenGLWidget and
                # Qt emits no error signal. Leave the remaining budget for CPU.
                def check_initial_context():
                    if not state["finishing"] and not state["ready"] and not overlay.isValid():
                        finish("native_render_failed")

                QTimer.singleShot(1000, check_initial_context)
                app.exec()
            timer.stop()
        finally:
            if display_check is not None:
                try:
                    if not display_check.close():
                        cleanup_error = "DisplayProbeCleanupError"
                except Exception:
                    cleanup_error = "DisplayProbeCleanupError"
            if overlay is not None:
                try:
                    overlay.close()
                    cleanup_error = cleanup_error or overlay.resource_cleanup_error
                except Exception:
                    cleanup_error = "NativeCleanupError"
            if (overlay is None or not overlay._owns_sdk) and not cleanup_error:
                try:
                    bank_pins.close()
                except Exception:
                    cleanup_error = "BankCleanupError"
                if not cleanup_error:
                    try:
                        pin_context.__exit__(None, None, None)
                        pins_released = True
                    except Exception:
                        cleanup_error = "SnapshotCleanupError"
            if not pins_released:
                # Retain bank/model pins through unconfirmed native or pin
                # disposal. Only OS process exit can prove reclamation then.
                force_exit = True
                failed_code = "cleanup_failed"
    except RenderWireError as error:
        failed_code = failed_code or error.code
    except MemoryError:
        failed_code = failed_code or "memory_exhausted"
    except Exception:
        failed_code = failed_code or ("invalid_snapshot" if overlay is None else "native_render_failed")
    finally:
        if overlay is not None and overlay._owns_sdk:
            try:
                overlay.close()
            except Exception:
                cleanup_error = "NativeCleanupError"
        try:
            collection_scope.close()
        except Exception:
            cleanup_error = cleanup_error or "FrameCollectionCleanupError"
            failed_code = failed_code or "cleanup_failed"
            force_exit = True
        if transport is None:
            transport = _ChildTransport(channel, token)
        try:
            if failed_code:
                transport.emit("failed", {"code": failed_code})
            transport.emit("closed", {"window_closed": overlay is None or not overlay.isVisible(),
                "sdk_owner_released": overlay is None or not overlay._owns_sdk,
                "snapshot_pins_released": pins_released, "cleanup_error_type": cleanup_error})
            transport.finish.set()
            transport.thread.join(2.0)
        except Exception:
            pass
        channel.close()
        if force_exit:
            os._exit(0)
