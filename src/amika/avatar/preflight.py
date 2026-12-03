"""Isolate initial Cubism parsing and consistency checks from the GUI process.

This checks immutable metadata using the public non-rendering loader. Textures,
OpenGL, later file changes, and full animation fidelity remain separate gates.
The child sends bounded JSON, never pickle, back across its private IPC socket.
"""

from dataclasses import dataclass, field, replace
import hashlib
import json
import math
import multiprocessing as mp
import os
from pathlib import Path, PureWindowsPath
import socket
import struct
import sys
import threading
import time

from .binding import BindingUnavailable, import_binding
from .file_worker import (
    FileWireError, descriptor_from_wire, descriptor_to_wire, receive_frame, send_frame,
)
from .model import ModelDescriptor
from amika.core.process_lifetime import ProcessLifetimeError, ensure_process_lifetime


MAX_RESULT_BYTES = 2 * 1024 * 1024
MAX_PARAMETERS = 8192
CODES = frozenset({
    "ok", "invalid_descriptor", "invalid_model", "binding_unavailable",
    "native_failed", "native_crash", "worker_failed", "worker_protocol",
    "timeout", "cancelled", "cleanup_failed",
})
CODES |= {"ownership_failed"}


@dataclass(frozen=True)
class PreflightResult:
    valid: bool
    code: str
    descriptor_digest: str
    parameter_ids: tuple[str, ...] = field(default=(), repr=False)

    @property
    def parameter_count(self) -> int:
        return len(self.parameter_ids)


class _Rejected(Exception):
    def __init__(self, code):
        self.code = code


def _digest(descriptor):
    if (not isinstance(descriptor, ModelDescriptor)
            or not isinstance(descriptor.path, Path) or not descriptor.path.is_absolute()
            or not isinstance(descriptor.model_json, str) or not descriptor.model_json
            or len(descriptor.model_json.encode("utf-8")) > 8 * 1024 * 1024):
        raise ValueError("An immutable validated ModelDescriptor is required")
    data = descriptor.path.as_posix() + "\0" + descriptor.model_json
    return hashlib.sha256(data.encode("utf-8")).hexdigest()


def _parameter_ids(value):
    if (not isinstance(value, (tuple, list)) or not 1 <= len(value) <= MAX_PARAMETERS
            or any(not isinstance(item, str) or not item or "\0" in item
                   or len(item.encode("utf-8")) > 256 for item in value)
            or len(set(value)) != len(value)):
        raise _Rejected("invalid_model")
    return tuple(value)


def _moc_reference(descriptor):
    """Recheck the immutable snapshot's native entry path, without rereading JSON."""
    try:
        data = json.loads(descriptor.model_json)
        moc = data["FileReferences"]["Moc"]
        if (data.get("Version") != 3 or "model" in data
                or not isinstance(moc, str) or not moc or "\0" in moc or ":" in moc
                or PureWindowsPath(moc).is_absolute() or PureWindowsPath(moc).drive):
            raise ValueError()
        root = descriptor.path.parent
        target = (root / moc.replace("\\", "/")).resolve(strict=True)
        if not target.is_relative_to(root) or target not in descriptor.references:
            raise ValueError()
        return moc
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        raise _Rejected("invalid_descriptor") from None


def _inspect_descriptor(descriptor, *, module_factory=import_binding):
    """Child-only SDK operation; injectable native fixture for deterministic checks."""
    digest = _digest(descriptor)
    module = native = None
    initialized = False
    result = PreflightResult(False, "native_failed", digest)
    try:
        moc = _moc_reference(descriptor)
        module = module_factory()
        required = ("LoadFromJsonString", "IsV3", "HasMocConsistencyFromFile", "GetParamIds")
        if any(not hasattr(module.Model, name) for name in required):
            raise _Rejected("binding_unavailable")
        module.enableLog(False)
        module.init()
        initialized = True
        native = module.Model()
        native.LoadFromJsonString(json_data=descriptor.model_json, create_renderer=False,
                                  root_path=descriptor.path.parent.as_posix())
        if not native.IsV3() or not native.HasMocConsistencyFromFile(moc):
            raise _Rejected("invalid_model")
        parameters = _parameter_ids(native.GetParamIds())
        result = PreflightResult(True, "ok", digest, parameters)
    except _Rejected as error:
        result = PreflightResult(False, error.code, digest)
    except (BindingUnavailable, ImportError, OSError):
        result = PreflightResult(False, "binding_unavailable", digest)
    except ValueError:
        result = PreflightResult(False, "invalid_model", digest)
    except Exception:
        result = PreflightResult(False, "native_failed", digest)
    finally:
        # No renderer was created. Destroy the model before global SDK disposal.
        # A native destructor crash ends this child and cannot publish success.
        native = None
        if initialized:
            try:
                module.dispose()
            except Exception:
                result = PreflightResult(False, "cleanup_failed", digest)
    return result


def _run_preflight(channel):
    """Spawn target. Vendor stdout/stderr and private asset paths stay discarded."""
    try:
        sink = open(os.devnull, "w", encoding="utf-8")
        os.dup2(sink.fileno(), 1)
        os.dup2(sink.fileno(), 2)
        sys.stdout = sink
        sys.stderr = sink
        if os.name == "nt":
            import ctypes
            # Do not allow malformed native assets to open a crash dialog.
            ctypes.windll.kernel32.SetErrorMode(0x0001 | 0x0002 | 0x8000)
        try:
            descriptor = descriptor_from_wire(json.loads(receive_frame(channel)))
        except (FileWireError, ValueError, TypeError, OSError):
            return
        result = _inspect_descriptor(descriptor)
        payload = json.dumps({"valid": result.valid, "code": result.code,
                              "digest": result.descriptor_digest,
                              "parameters": result.parameter_ids},
                             ensure_ascii=True, separators=(",", ":")).encode("ascii")
        if len(payload) > MAX_RESULT_BYTES:
            return
        channel.settimeout(1.0)
        channel.sendall(struct.pack("!I", len(payload)) + payload)
    finally:
        channel.close()


def _decode_result(data, digest):
    try:
        value = json.loads(data)
        if (not isinstance(value, dict) or set(value) != {"valid", "code", "digest", "parameters"}
                or type(value["valid"]) is not bool or value["code"] not in CODES
                or value["digest"] != digest or value["valid"] != (value["code"] == "ok")):
            raise ValueError()
        parameters = _parameter_ids(value["parameters"]) if value["valid"] else ()
        if not value["valid"] and value["parameters"] != []:
            raise ValueError()
        return PreflightResult(value["valid"], value["code"], digest, parameters)
    except (ValueError, TypeError, KeyError, UnicodeError, _Rejected):
        raise _Rejected("worker_protocol") from None


def _stop_child(process, timeout=0.6):
    deadline = time.monotonic() + max(0.0, timeout)
    process.join(timeout=min(0.1, max(0.0, deadline - time.monotonic())))
    if process.is_alive():
        process.terminate()
        process.join(timeout=min(0.25, max(0.0, deadline - time.monotonic())))
    if process.is_alive():
        process.kill()
        process.join(timeout=min(0.25, max(0.0, deadline - time.monotonic())))
    return not process.is_alive()


class NativeModelPreflight:
    """Poll from Qt; all process startup, native work and IPC run off its thread.

    Keep the descriptor's files alive and unchanged until stopped is true. The
    caller must fence superseded selections before using result.parameter_ids.
    stopped confirms child exit; close() also confirms owned handle release. It
    is a bounded join for worker tasks or after the GUI loop has exited.
    """

    def __init__(self, descriptor: ModelDescriptor, *, timeout: float = 10.0):
        if type(timeout) not in (int, float) or not math.isfinite(timeout) or not 0.1 <= timeout <= 60:
            raise ValueError("Preflight timeout must be between 0.1 and 60 seconds")
        self.descriptor_digest = _digest(descriptor)
        self.deadline = time.monotonic() + timeout
        self.cancelled = threading.Event()
        self._result = None
        self._process = None
        self.stopped = False
        self.thread = threading.Thread(target=self._control, args=(descriptor,),
                                       name="amika-avatar-preflight", daemon=False)
        self.thread.start()

    @property
    def result(self):
        result = self._result
        if result is not None and self.cancelled.is_set():
            return replace(result, valid=False, code="cancelled", parameter_ids=())
        return result

    def poll(self) -> bool:
        return self.result is not None

    def cancel(self):
        self.cancelled.set()

    def _control(self, descriptor):
        receiver = sender = process = None
        started = False
        code, candidate = "worker_failed", None
        try:
            if self.cancelled.is_set():
                raise _Rejected("cancelled")
            ensure_process_lifetime()
            # The local socketpair is private process IPC, never HTTP/WebSocket.
            # Timed recv avoids an unbounded Pipe.recv on a partial child write.
            receiver, sender = socket.socketpair()
            context = mp.get_context("spawn")
            # Large descriptors travel over cancellable socket writes after
            # Windows bootstrap has returned an owned process handle.
            process = context.Process(target=_run_preflight, args=(sender,),
                                      name="amika-native-model-check", daemon=True)
            self._process = process
            process.start()
            started = True
            sender.close()
            sender = None
            request = json.dumps(descriptor_to_wire(descriptor), ensure_ascii=False,
                                 allow_nan=False, separators=(",", ":")).encode("utf-8")
            send_frame(receiver, request, self.cancelled, self.deadline)
            receiver.shutdown(socket.SHUT_WR)
            data, expected, ended = bytearray(), None, False
            while True:
                if self.cancelled.is_set():
                    raise _Rejected("cancelled")
                remaining = self.deadline - time.monotonic()
                if remaining <= 0:
                    raise _Rejected("timeout")
                if not ended:
                    receiver.settimeout(min(0.025, remaining))
                    try:
                        chunk = receiver.recv(65536)
                    except socket.timeout:
                        chunk = None
                    if chunk == b"":
                        ended = True
                    elif chunk:
                        data.extend(chunk)
                        if expected is None and len(data) >= 4:
                            expected = struct.unpack("!I", data[:4])[0]
                            if not 1 <= expected <= MAX_RESULT_BYTES:
                                raise _Rejected("worker_protocol")
                        if expected is not None and len(data) > expected + 4:
                            raise _Rejected("worker_protocol")
                else:
                    self.cancelled.wait(min(0.01, remaining))
                if ended and not process.is_alive():
                    if process.exitcode != 0:
                        raise _Rejected("native_crash")
                    if expected is None or len(data) != expected + 4:
                        raise _Rejected("worker_protocol")
                    candidate = _decode_result(data[4:], self.descriptor_digest)
                    break
        except _Rejected as error:
            code = error.code
        except FileWireError as error:
            code = error.code
        except ProcessLifetimeError as error:
            code = error.code
        except Exception:
            code = "worker_failed"
        finally:
            if started:
                try:
                    # A native crash can reset the socket during request/reply
                    # I/O before the ordinary EOF path observes its exit code.
                    # Observe natural exit before issuing any forced teardown.
                    process.join(timeout=0.1)
                    natural_exitcode = process.exitcode if not process.is_alive() else None
                    if candidate is None and code in ("worker_failed", "worker_protocol") and natural_exitcode not in (None, 0):
                        code = "native_crash"
                    self.stopped = _stop_child(process)
                    if self.stopped:
                        process.close()
                        self._process = None
                    else:
                        code, candidate = "cleanup_failed", None
                except Exception:
                    code, candidate = "cleanup_failed", None
            else:
                self.stopped = process is None or process.pid is None
            for channel in (receiver, sender):
                if channel is not None:
                    try:
                        channel.close()
                    except OSError:
                        code, candidate = "cleanup_failed", None
            # Deadline/cancellation can win while child teardown is finishing.
            if self.cancelled.is_set():
                code, candidate = "cancelled", None
            elif time.monotonic() >= self.deadline:
                code, candidate = "timeout", None
            self._result = candidate or PreflightResult(False, code, self.descriptor_digest)

    def close(self, timeout: float = 2.0) -> bool:
        if self._result is None:
            self.cancel()
        deadline = time.monotonic() + max(0.0, timeout)
        self.thread.join(timeout=max(0.0, deadline - time.monotonic()))
        if self.thread.is_alive():
            return False
        if self._process is not None:
            try:
                if not self.stopped:
                    self.stopped = _stop_child(self._process,
                                               max(0.0, deadline - time.monotonic()))
                if self.stopped:
                    self._process.close()
                    self._process = None
            except (OSError, ValueError):
                return False
        return self.stopped and self._process is None
