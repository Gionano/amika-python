"""Isolated, bounded feasibility checks for the candidate Native Core bridge.

This module never starts a renderer. Headless Core and synthetic motion evidence
cannot establish OpenGL, clipping, physics, model-motion, or visual parity.
"""

from dataclasses import dataclass, field
import hashlib
import json
import math
import multiprocessing as mp
from pathlib import Path
import re
import socket
import threading
import time
from types import MappingProxyType

from amika.core.process_lifetime import ProcessLifetimeError, ensure_process_lifetime
from .file_worker import (AvatarFileTask, FileWireError, _guard,
                          lease_from_wire, lease_to_wire, receive_frame, send_frame)


MAX_PROBE_JSON = 2 * 1024 * 1024
CODES = frozenset({"ok", "invalid_request", "invalid_model", "header_unverified",
    "artifact_rejected", "core_failed", "proof_failed", "worker_failed", "worker_crash",
    "worker_protocol", "timeout", "cancelled", "cleanup_failed", "ownership_failed"})
CODES |= {"native_render_failed", "unsupported_rendering"}
FIELDS = frozenset({"abi_profile", "core_version", "moc_version", "offscreen_count",
    "parameter_count", "part_count", "parameter_readback",
    "drawable_count", "evaluated_frames", "frame_sha256", "vertex_sha256",
    "geometry_changed", "part_readback",
    "independent_tracks", "synthetic_parameter_curves", "model_closed",
    "native_rendering_verified", "full_animation_parity"})


@dataclass(frozen=True)
class NativeCoreProbeResult:
    valid: bool
    code: str
    evidence: dict = field(default_factory=dict, repr=False)

    def __post_init__(self):
        copied = dict(self.evidence)
        for key, value in copied.items():
            if type(value) is list:
                copied[key] = tuple(value)
        object.__setattr__(self, "evidence", MappingProxyType(copied))

    def to_report(self):
        evidence = dict(self.evidence)
        for key, value in evidence.items():
            if type(value) is tuple:
                evidence[key] = list(value)
        return {"valid": self.valid, "code": self.code, "evidence": evidence}


def _encode(value):
    try:
        data = json.dumps(value, allow_nan=False, separators=(",", ":")).encode("utf-8")
    except (TypeError, ValueError, UnicodeError, RecursionError):
        raise FileWireError() from None
    if not 1 <= len(data) <= MAX_PROBE_JSON:
        raise FileWireError()
    return data


def _pairs(items):
    value = {}
    for key, item in items:
        if key in value:
            raise FileWireError()
        value[key] = item
    return value


def _decode(data):
    if not 1 <= len(data) <= MAX_PROBE_JSON:
        raise FileWireError()
    try:
        value = json.loads(data, object_pairs_hook=_pairs,
            parse_constant=lambda _: (_ for _ in ()).throw(FileWireError()))
    except (ValueError, UnicodeError, RecursionError):
        raise FileWireError() from None
    if type(value) is not dict:
        raise FileWireError()
    return value


def _request(dll, digest, lease):
    if not isinstance(dll, (str, Path)):
        raise FileWireError("invalid_request")
    path = Path(dll)
    if (not path.is_absolute() or ".." in path.parts or path.suffix.casefold() != ".dll"
            or "\0" in str(path) or len(str(path).encode("utf-8")) > 32768
            or not isinstance(digest, str) or re.fullmatch(r"[0-9a-f]{64}", digest) is None):
        raise FileWireError("invalid_request")
    return {"dll": str(path), "sha256": digest, "lease": lease_to_wire(lease)}


def _read_request(data):
    value = _decode(data)
    if set(value) != {"dll", "sha256", "lease"}:
        raise FileWireError()
    lease = lease_from_wire(value["lease"])
    from .snapshot import SnapshotLease
    if not isinstance(lease, SnapshotLease):
        raise FileWireError()
    _request(value["dll"], value["sha256"], lease)
    return Path(value["dll"]), value["sha256"], lease


def _response(data):
    value = _decode(data)
    if (set(value) != {"valid", "code", "evidence"} or type(value["valid"]) is not bool
            or type(value["code"]) is not str or value["code"] not in CODES
            or type(value["evidence"]) is not dict):
        raise FileWireError()
    evidence = value["evidence"]
    if not value["valid"]:
        if value["code"] == "ok" or evidence:
            raise FileWireError()
        return NativeCoreProbeResult(False, value["code"])
    if value["code"] != "ok" or set(evidence) != FIELDS:
        raise FileWireError()
    from .native_core import ABI_PROFILE, SUPPORTED_CORE_VERSIONS
    if evidence["abi_profile"] != ABI_PROFILE:
        raise FileWireError()
    for key, maximum in (("core_version", 0xffffffff), ("moc_version", 6),
                         ("offscreen_count", 4096), ("parameter_count", 16384),
                         ("part_count", 16384), ("drawable_count", 4096),
                         ("evaluated_frames", 8)):
        if type(evidence[key]) is not int or not 0 <= evidence[key] <= maximum:
            raise FileWireError()
    if (evidence["core_version"] not in SUPPORTED_CORE_VERSIONS
            or any(evidence[key] == 0 for key in ("moc_version", "parameter_count", "part_count", "drawable_count"))
            or evidence["evaluated_frames"] != 3):
        raise FileWireError()
    for key in ("frame_sha256", "vertex_sha256"):
        if (type(evidence[key]) is not list or len(evidence[key]) != 3
                or any(type(item) is not str or re.fullmatch(r"[0-9a-f]{64}", item) is None
                       for item in evidence[key])):
            raise FileWireError()
    if len(set(evidence["vertex_sha256"])) < 2:
        raise FileWireError()
    for key in ("parameter_readback", "part_readback", "independent_tracks",
                "synthetic_parameter_curves", "model_closed", "geometry_changed"):
        if evidence[key] is not True:
            raise FileWireError()
    if evidence["native_rendering_verified"] is not False or evidence["full_animation_parity"] is not False:
        raise FileWireError()
    return NativeCoreProbeResult(True, "ok", evidence)


def _linear_motion(name, lower, upper):
    return {"Version": 3, "FadeInTime": 0.0, "FadeOutTime": 0.0,
        "Meta": {"Duration": 1.0, "Fps": 30.0, "Loop": False,
                 "AreBeziersRestricted": False, "CurveCount": 1,
                 "TotalSegmentCount": 1, "TotalPointCount": 2},
        "Curves": [{"Target": "Parameter", "Id": name,
                    "Segments": [0.0, lower, 0, 1.0, upper]}]}


def _pose_parameter(catalogue):
    for name in ("ParamAngleX", "ParamBodyAngleX", "ParamAngleY", "ParamBodyAngleY"):
        parameter = catalogue.get(name)
        if parameter is not None and parameter.maximum > parameter.minimum:
            return name, parameter
    return max(catalogue.items(), key=lambda pair: pair[1].maximum - pair[1].minimum)


def _hash_geometry(value):
    digest = hashlib.sha256()
    for chunk in json.JSONEncoder(allow_nan=False, separators=(",", ":")).iterencode(value):
        digest.update(chunk.encode("utf-8"))
    return digest.hexdigest()


def _evaluate(core, moc):
    """Read three evaluated frames; motion fixtures use this same actual model."""
    from .native_core import ABI_PROFILE
    from .native_motion import MotionTracks, parse_motion
    model = core.create_model(moc)
    try:
        catalogue = model.parameter_catalogue
        name, parameter = _pose_parameter(catalogue)
        span = parameter.maximum - parameter.minimum
        if span <= 0:
            raise FileWireError("proof_failed")
        idle = parse_motion(_linear_motion(name, parameter.minimum + span * .2,
                                           parameter.minimum + span * .4), catalogue)
        action = parse_motion(_linear_motion(name, parameter.minimum + span * .6,
                                             parameter.minimum + span * .8), catalogue)
        tracks = MotionTracks(catalogue)
        tracks.start_idle(idle, 0.0, loop=True)
        token = tracks.start_action(action, 0.0)
        baseline = model.parameter_values()
        composed = tracks.compose(baseline, .5)
        tracks.cancel(token, .5, fade_out=0.0)
        cancelled = tracks.compose(baseline, .5)
        independent = (composed.values[name] != composed.idle_values[name]
                       and cancelled.values[name] == composed.idle_values[name])
        if not independent:
            raise FileWireError("proof_failed")
        part_values = model.part_opacities()
        if not part_values:
            raise FileWireError("proof_failed")
        part = next(iter(part_values))
        model.set_part_opacity(part, .25)
        part_readback = math.isclose(model.part_opacities()[part], .25, abs_tol=1e-6)
        model.set_part_opacity(part, part_values[part])
        if not part_readback:
            raise FileWireError("proof_failed")
        hashes = []
        vertex_hashes = []
        count = 0
        for values in (baseline, composed.values, cancelled.values):
            for identity, value in values.items():
                model.set_parameter(identity, value)
            model.update()
            if not math.isclose(model.parameter_values()[name], values[name], rel_tol=1e-6, abs_tol=1e-5):
                raise FileWireError("proof_failed")
            drawables = model.drawables()
            count = len(drawables)
            if count == 0:
                raise FileWireError("proof_failed")
            # Geometry stays in the child; reports contain only aggregate hashes.
            hashes.append(_hash_geometry({"drawables": [
                {"index": d.index, "opacity": d.opacity, "flags": d.dynamic_flags,
                 "order": d.render_order, "vertices": d.vertices} for d in drawables
            ]}))
            vertex_hashes.append(_hash_geometry({"vertices": [
                {"index": d.index, "vertices": d.vertices} for d in drawables]}))
        if len(set(vertex_hashes)) < 2:
            raise FileWireError("proof_failed")
        evidence = {"abi_profile": ABI_PROFILE, "core_version": core.version,
            "moc_version": model.moc_version, "offscreen_count": model.offscreen_count,
            "parameter_count": len(catalogue), "part_count": len(part_values),
            "drawable_count": count, "evaluated_frames": len(hashes), "frame_sha256": hashes,
            "vertex_sha256": vertex_hashes, "geometry_changed": True,
            "parameter_readback": True, "part_readback": part_readback,
            "independent_tracks": independent,
            "synthetic_parameter_curves": True, "model_closed": True,
            "native_rendering_verified": False, "full_animation_parity": False}
    finally:
        model.close()
    return evidence


def _run_probe(channel):
    result = NativeCoreProbeResult(False, "core_failed")
    try:
        dll, digest, lease = _read_request(receive_frame(channel))
        from .native_core import NativeCore, REQUIRED_EXPORTS, VERIFIED_HEADER_SHA256
        if VERIFIED_HEADER_SHA256 is None:
            result = NativeCoreProbeResult(False, "header_unverified")
        else:
            from .native_core_admission import pin_admitted_core, NativeCoreAdmissionError
            from .snapshot import pin_snapshot, _read_pin
            try:
                with pin_admitted_core(dll, digest, REQUIRED_EXPORTS), pin_snapshot(lease):
                    metadata = json.loads(lease.descriptor.model_json)
                    moc_path = lease._directory / metadata["FileReferences"]["Moc"]
                    with _read_pin(moc_path, snapshot_file=True) as source:
                        moc = source.read(64 * 1024 * 1024 + 1)
                    if not 1 <= len(moc) <= 64 * 1024 * 1024:
                        raise FileWireError("invalid_model")
                    core = NativeCore.from_dll(dll)
                    result = NativeCoreProbeResult(True, "ok", _evaluate(core, moc))
            except NativeCoreAdmissionError:
                result = NativeCoreProbeResult(False, "artifact_rejected")
    except FileWireError as error:
        result = NativeCoreProbeResult(False, error.code if error.code in CODES else "invalid_request")
    except Exception:
        result = NativeCoreProbeResult(False, "core_failed")
    try:
        send_frame(channel, _encode(result.to_report()), deadline=time.monotonic() + 1.0)
    except (FileWireError, OSError):
        pass
    finally:
        channel.close()


class NativeCoreProbeTask(AvatarFileTask):
    """Reuse owned filesystem-task cleanup; Core executes only in its child.

    Construction starts a controller thread. Interactive Qt code must use poll,
    result, and cancel; wait/close are for console checks or background shutdown.
    """

    def __init__(self, dll, expected_sha256, lease, *, timeout=20.0, worker_target=_run_probe):
        if type(timeout) not in (int, float) or not math.isfinite(timeout) or not .1 <= timeout <= 120:
            raise ValueError("Core probe timeout must be between 0.1 and 120 seconds.")
        self.cancelled = threading.Event()
        self.deadline = time.monotonic() + timeout
        self._result = self._process = None
        self._child_stopped = False
        self._natural_exitcode = None
        self._channels = []
        self._cleanup_lock = threading.Lock()
        self.thread = threading.Thread(target=self._control,
            args=((dll, expected_sha256, lease), worker_target),
            name="amika-core-probe-controller", daemon=False)
        self.thread.start()

    @property
    def result(self):
        if self._result is not None and self.cancelled.is_set():
            return NativeCoreProbeResult(False, "cancelled")
        return self._result

    def _encode_request(self, args):
        return _encode(_request(*args))

    def _decode_response(self, payload):
        return _response(payload)

    def _control(self, args, worker_target):
        candidate, code = None, "worker_failed"
        try:
            _guard(self.cancelled, self.deadline)
            payload = self._encode_request(args)
            ensure_process_lifetime()
            receiver, sender = socket.socketpair()
            self._channels.extend((receiver, sender))
            process = mp.get_context("spawn").Process(target=worker_target, args=(sender,),
                name="amika-core-probe", daemon=True)
            self._process = process
            process.start()
            sender.close()
            self._channels.remove(sender)
            send_frame(receiver, payload, self.cancelled, self.deadline)
            receiver.shutdown(socket.SHUT_WR)
            response = receive_frame(receiver, self.cancelled, self.deadline)
            while process.is_alive():
                _guard(self.cancelled, self.deadline)
                self.cancelled.wait(.01)
            if process.exitcode != 0:
                raise FileWireError("worker_crash")
            _guard(self.cancelled, self.deadline)
            candidate = self._decode_response(response)
        except (FileWireError, ProcessLifetimeError) as error:
            code = error.code
        except (ValueError, TypeError, AttributeError):
            code = "invalid_request"
        except Exception:
            code = "worker_failed"
        finally:
            if not self._release(.6):
                code, candidate = "cleanup_failed", None
            elif code in ("worker_failed", "worker_protocol") and self._natural_exitcode not in (None, 0):
                code = "worker_crash"
            if self.cancelled.is_set():
                code, candidate = "cancelled", None
            elif time.monotonic() >= self.deadline:
                code, candidate = "timeout", None
            self._result = candidate or NativeCoreProbeResult(False, code if code in CODES else "worker_failed")
