"""Discover Native Core parameters in an owned child before snapshot creation.

Only immutable descriptor metadata and bounded JSON cross process IPC. This
checks MOC admission and parameter discovery; rendering remains a separate gate.
"""

from contextlib import ExitStack
from dataclasses import dataclass, field
import hashlib
import math
import os
from pathlib import Path, PureWindowsPath
import posixpath
import re
import stat
import sys
import time

from .file_worker import (
    FileWireError, MAX_FRAME_BYTES, MAX_JSON_BYTES, _encode, _json,
    descriptor_from_wire, descriptor_to_wire, receive_frame, send_frame,
)
from .model import ModelDescriptor, ModelValidationError
from .native_core_probe import CODES as PROBE_CODES, NativeCoreProbeTask


MAX_RESULT_BYTES = 2 * 1024 * 1024
MAX_PARAMETERS = 8192
MAX_MOC_BYTES = 64 * 1024 * 1024
CODES = PROBE_CODES | {"invalid_descriptor"}


@dataclass(frozen=True)
class CorePreflightResult:
    valid: bool
    code: str
    descriptor_digest: str
    parameter_ids: tuple[str, ...] = field(default=(), repr=False)

    @property
    def parameter_count(self):
        return len(self.parameter_ids)


def _digest(descriptor):
    """Pure descriptor admission; never resolve or open an asset in the parent."""
    if (not isinstance(descriptor, ModelDescriptor)
            or not isinstance(descriptor.path, Path) or not descriptor.path.is_absolute()
            or not isinstance(descriptor.model_json, str) or not descriptor.model_json):
        raise ValueError("An immutable validated ModelDescriptor is required.")
    try:
        if len(descriptor.model_json.encode("utf-8")) > MAX_JSON_BYTES:
            raise ValueError()
        descriptor_to_wire(descriptor)
        data = descriptor.path.as_posix() + "\0" + descriptor.model_json
        return hashlib.sha256(data.encode("utf-8")).hexdigest()
    except (ValueError, AttributeError, TypeError, UnicodeError):
        raise ValueError("An immutable validated ModelDescriptor is required.") from None


def _dll_selection(dll, sha256):
    if not isinstance(dll, (str, Path)):
        raise FileWireError("invalid_request")
    path = Path(dll)
    if (not path.is_absolute() or ".." in path.parts or "\0" in str(path)
            or path.suffix.casefold() != ".dll" or len(str(path).encode("utf-8")) > 32768
            or type(sha256) is not str or re.fullmatch(r"[0-9a-f]{64}", sha256) is None):
        raise FileWireError("invalid_request")
    return path


def _request(dll, sha256, descriptor):
    try:
        path = _dll_selection(dll, sha256)
        digest = _digest(descriptor)
        return {"dll": str(path), "sha256": sha256, "digest": digest,
                "descriptor": descriptor_to_wire(descriptor)}
    except (ValueError, TypeError, AttributeError, UnicodeError):
        raise FileWireError("invalid_request") from None


def _read_request(payload):
    if not 1 <= len(payload) <= MAX_FRAME_BYTES:
        raise FileWireError()
    data = _json(payload)
    if type(data) is not dict or set(data) != {"dll", "sha256", "digest", "descriptor"}:
        raise FileWireError()
    try:
        descriptor = descriptor_from_wire(data["descriptor"])
        admitted = _request(data["dll"], data["sha256"], descriptor)
        if type(data["digest"]) is not str or data["digest"] != admitted["digest"]:
            raise FileWireError()
        return Path(data["dll"]), data["sha256"], descriptor
    except (ValueError, TypeError, AttributeError, UnicodeError):
        raise FileWireError() from None


def _parameter_ids(value):
    if (type(value) not in (tuple, list) or not 1 <= len(value) <= MAX_PARAMETERS
            or any(type(item) is not str or not item or "\0" in item
                   or len(item.encode("utf-8")) > 256 for item in value)
            or len(set(value)) != len(value)):
        raise FileWireError("invalid_model")
    return tuple(value)


def _moc_reference(descriptor):
    """Select the immutable lexical MOC path; filesystem pins check its nodes."""
    try:
        data = _json(descriptor.model_json)
        references = data["FileReferences"]
        moc = references["Moc"]
        if (type(data.get("Version")) is not int or data["Version"] != 3 or "model" in data
                or type(moc) is not str or not moc or "\0" in moc or ":" in moc
                or PureWindowsPath(moc).is_absolute() or PureWindowsPath(moc).drive):
            raise ValueError()
        relative = posixpath.normpath(moc.replace("\\", "/"))
        if relative == ".." or relative.startswith(("../", "/")):
            raise ValueError()
        root = descriptor.path.parent
        target = root / relative
        if (target not in descriptor.references or not target.is_relative_to(root)
                or any(not path.is_relative_to(root) for path in descriptor.references)):
            raise ValueError()
        return target
    except (ValueError, TypeError, AttributeError, KeyError, UnicodeError):
        raise FileWireError("invalid_descriptor") from None


def _inspect_descriptor(descriptor, *, dll, sha256, core_factory=None, core_pin=None):
    """Child-only file/native operation, with explicit cleanup before success."""
    digest = _digest(descriptor)
    result = CorePreflightResult(False, "core_failed", digest)
    model = None
    pins = ExitStack()
    try:
        _dll_selection(dll, sha256)
        moc_path = _moc_reference(descriptor)
        from .native_core import NativeCore, NativeCoreError, REQUIRED_EXPORTS, VERIFIED_HEADER_SHA256
        from .native_core_admission import pin_admitted_core
        if VERIFIED_HEADER_SHA256 is None:
            raise FileWireError("header_unverified")
        from .physics import _pin_cache
        from .snapshot import _identity, _read_pin
        try:
            # Source files may have aliases. Windows read handles still deny
            # writes/deletion through those aliases; snapshot-only link checks
            # belong to the later private snapshot stage.
            pins.enter_context(_pin_cache(moc_path.parent))
            source = pins.enter_context(_read_pin(moc_path, snapshot_file=False))
            before = os.fstat(source.fileno())
            if not stat.S_ISREG(before.st_mode) or not 4 <= before.st_size <= MAX_MOC_BYTES:
                raise FileWireError("invalid_model")
            moc = source.read(MAX_MOC_BYTES + 1)
            if (len(moc) != before.st_size or moc[:4] != b"MOC3"
                    or _identity(before) != _identity(os.fstat(source.fileno()))):
                raise FileWireError("invalid_model")
        except (ModelValidationError, OSError):
            raise FileWireError("invalid_descriptor") from None
        pins.enter_context((core_pin or pin_admitted_core)(dll, sha256, REQUIRED_EXPORTS))
        core = (core_factory or NativeCore.from_dll)(dll)
        try:
            model = core.create_model(moc)
            parameters = _parameter_ids(tuple(model.parameter_catalogue))
            result = CorePreflightResult(True, "ok", digest, parameters)
        except NativeCoreError as error:
            result = CorePreflightResult(False, "invalid_model" if error.code in
                {"invalid_moc", "unsupported_moc_version"} else "core_failed", digest)
    except FileWireError as error:
        result = CorePreflightResult(False, error.code if error.code in CODES else
                                     "invalid_descriptor", digest)
    except Exception as error:
        # The imports above are child-local; this branch also covers allocation
        # failures without passing native diagnostics or private paths into IPC.
        from .native_core_admission import NativeCoreAdmissionError
        result = CorePreflightResult(False, "artifact_rejected" if isinstance(
            error, NativeCoreAdmissionError) else "core_failed", digest)
    finally:
        if model is not None:
            try:
                model.close()
            except Exception:
                result = CorePreflightResult(False, "cleanup_failed", digest)
        try:
            pins.close()
        except Exception:
            result = CorePreflightResult(False, "cleanup_failed", digest)
    return result


def _report(result):
    return {"valid": result.valid, "code": result.code,
            "digest": result.descriptor_digest, "parameters": list(result.parameter_ids)}


def _decode_result(payload, digest):
    try:
        if not 1 <= len(payload) <= MAX_RESULT_BYTES:
            raise FileWireError()
        data = _json(payload)
        if (type(data) is not dict or set(data) != {"valid", "code", "digest", "parameters"}
                or type(data["valid"]) is not bool or type(data["code"]) is not str
                or data["code"] not in CODES or data["digest"] != digest
                or data["valid"] != (data["code"] == "ok")):
            raise FileWireError()
        parameters = _parameter_ids(data["parameters"]) if data["valid"] else ()
        if not data["valid"] and data["parameters"] != []:
            raise FileWireError()
        return CorePreflightResult(data["valid"], data["code"], digest, parameters)
    except (ValueError, TypeError, AttributeError, UnicodeError):
        raise FileWireError() from None


def _run_preflight(channel):
    """Spawn target: no native diagnostics or asset contents leave this child."""
    try:
        sink = open(os.devnull, "w", encoding="utf-8")
        os.dup2(sink.fileno(), 1)
        os.dup2(sink.fileno(), 2)
        sys.stdout = sink
        sys.stderr = sink
        if os.name == "nt":
            import ctypes
            ctypes.windll.kernel32.SetErrorMode(0x0001 | 0x0002 | 0x8000)
        dll, sha256, descriptor = _read_request(receive_frame(channel))
        result = _inspect_descriptor(descriptor, dll=dll, sha256=sha256)
        payload = _encode(_report(result))
        if len(payload) <= MAX_RESULT_BYTES:
            send_frame(channel, payload, deadline=time.monotonic() + 1.0)
    except (FileWireError, OSError, ValueError):
        pass
    finally:
        channel.close()


class CoreModelPreflight(NativeCoreProbeTask):
    """Preflight-compatible task with Core execution confined to its child."""

    def __init__(self, descriptor, *, dll, sha256, timeout=10.0):
        if (type(timeout) not in (int, float) or not math.isfinite(timeout)
                or not .1 <= timeout <= 60):
            raise ValueError("Core preflight timeout must be between 0.1 and 60 seconds.")
        self.descriptor_digest = _digest(descriptor)
        super().__init__(dll, sha256, descriptor, timeout=timeout, worker_target=_run_preflight)

    @property
    def result(self):
        result = self._result
        if result is None:
            return None
        if self.cancelled.is_set():
            return CorePreflightResult(False, "cancelled", self.descriptor_digest)
        if isinstance(result, CorePreflightResult):
            return result
        return CorePreflightResult(False, result.code, self.descriptor_digest)

    def _encode_request(self, args):
        return _encode(_request(*args))

    def _decode_response(self, payload):
        return _decode_result(payload, self.descriptor_digest)
