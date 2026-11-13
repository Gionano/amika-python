"""Explicit microphone capture with bounded socket IPC and owned child cleanup."""

import base64
import binascii
import json
import math
import multiprocessing as mp
import socket
import struct
import threading
import time

from amika.core.process_lifetime import ProcessLifetimeError, ensure_process_lifetime


SAMPLE_RATE = 16000
MAX_PCM_BYTES = 30 * SAMPLE_RATE * 2
MAX_FRAME_BYTES = (MAX_PCM_BYTES * 4 + 2) // 3 + 256
_FAILURES = frozenset({"capture_failed", "capture_empty", "capture_invalid_pcm"})
FAILURE_CODES = _FAILURES | {"capture_protocol", "capture_timeout", "capture_cancelled",
                           "capture_start_failed", "capture_worker_crash", "capture_cleanup_failed",
                           "ownership_failed"}


class CaptureError(RuntimeError):
    def __init__(self, code="capture_protocol"):
        self.code = code
        super().__init__(code)


def _guard(cancelled, deadline):
    if cancelled is not None and cancelled.is_set():
        raise CaptureError("capture_cancelled")
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise CaptureError("capture_timeout")
    return remaining


def _encode(ok, value):
    if ok:
        data = {"version": 1, "ok": True, "pcm": base64.b64encode(value).decode("ascii")}
    else:
        data = {"version": 1, "ok": False, "code": value}
    payload = json.dumps(data, allow_nan=False, separators=(",", ":")).encode("ascii")
    if not 1 <= len(payload) <= MAX_FRAME_BYTES:
        raise CaptureError()
    return payload


def _pairs(items):
    result = {}
    for key, value in items:
        if key in result:
            raise CaptureError()
        result[key] = value
    return result


def _decode(payload, seconds):
    try:
        data = json.loads(payload, object_pairs_hook=_pairs,
                          parse_constant=lambda _: (_ for _ in ()).throw(ValueError()))
        if (type(data) is not dict or type(data.get("version")) is not int
                or data["version"] != 1 or type(data.get("ok")) is not bool):
            raise CaptureError()
        if not data["ok"]:
            if set(data) != {"version", "ok", "code"} or data["code"] not in _FAILURES:
                raise CaptureError()
            return False, data["code"]
        if set(data) != {"version", "ok", "pcm"} or not isinstance(data["pcm"], str):
            raise CaptureError()
        pcm = base64.b64decode(data["pcm"], validate=True)
        if not pcm or len(pcm) % 2 or len(pcm) > round(seconds * SAMPLE_RATE) * 2:
            raise CaptureError()
        return True, pcm
    except (ValueError, UnicodeError, TypeError, binascii.Error, RecursionError):
        raise CaptureError() from None


def _send_frame(channel, payload, *, deadline):
    data = memoryview(struct.pack("!I", len(payload)) + payload)
    while data:
        channel.settimeout(min(0.025, _guard(None, deadline)))
        try:
            sent = channel.send(data[:65536])
        except socket.timeout:
            continue
        if not sent:
            raise CaptureError()
        data = data[sent:]


def _receive_frame(channel, cancelled, deadline, *, tick=None):
    data, expected = bytearray(), None
    while True:
        channel.settimeout(min(0.025, _guard(cancelled, deadline)))
        if tick is not None:
            tick()
        try:
            chunk = channel.recv(65536)
        except socket.timeout:
            continue
        if not chunk:
            if expected is None or len(data) != expected + 4:
                raise CaptureError()
            return bytes(data[4:])
        data.extend(chunk)
        if expected is None and len(data) >= 4:
            expected = struct.unpack("!I", data[:4])[0]
            if not 1 <= expected <= MAX_FRAME_BYTES:
                raise CaptureError()
        if expected is not None and len(data) > expected + 4:
            raise CaptureError()


def _capture(channel, seconds):
    """Only this explicitly requested child constructs native capture objects."""
    from .dmo import VoiceCaptureDmo

    result = False, "capture_failed"
    try:
        with VoiceCaptureDmo() as dmo:
            pcm = dmo.capture_pcm(seconds)
        if type(pcm) is not bytes or len(pcm) % 2 or len(pcm) > round(seconds * SAMPLE_RATE) * 2:
            result = False, "capture_invalid_pcm"
        elif not pcm:
            result = False, "capture_empty"
        else:
            result = True, pcm
    except Exception:
        # Native diagnostics can contain paths/device identifiers. The boundary
        # exposes only a fixed code and never lower-level exception text.
        result = False, "capture_failed"
    try:
        _send_frame(channel, _encode(*result), deadline=time.monotonic() + 2.0)
    except (CaptureError, OSError):
        pass
    finally:
        channel.close()


def _capture_ptt(channel, seconds, finished, admitted=None):
    """A release ends native sampling gracefully; the controller fences cancel."""
    from .dmo import VoiceCaptureDmo

    result = False, "capture_failed"
    try:
        if admitted is not None:
            # Process.start() may block its controller while this child is
            # already alive. No native capture object exists before admission.
            while not finished.is_set() and not admitted.is_set():
                time.sleep(.005)
        if finished.is_set():
            result = False, "capture_empty"
        else:
            with VoiceCaptureDmo() as dmo:
                pcm = dmo.capture_pcm(seconds, cancelled=finished.is_set)
            if (type(pcm) is not bytes or len(pcm) % 2
                    or len(pcm) > round(seconds * SAMPLE_RATE) * 2):
                result = False, "capture_invalid_pcm"
            elif not pcm:
                result = False, "capture_empty"
            else:
                result = True, pcm
    except Exception:
        result = False, "capture_failed"
    try:
        _send_frame(channel, _encode(*result), deadline=time.monotonic() + 2.0)
    except (CaptureError, OSError):
        pass
    finally:
        channel.close()


def _reap(process, timeout):
    deadline = time.monotonic() + max(0.0, timeout)
    process.join(timeout=min(0.1, max(0.0, deadline - time.monotonic())))
    natural_exitcode = process.exitcode if not process.is_alive() else None
    if process.is_alive():
        process.terminate()
        process.join(timeout=min(0.25, max(0.0, deadline - time.monotonic())))
    if process.is_alive():
        process.kill()
        process.join(timeout=min(0.25, max(0.0, deadline - time.monotonic())))
    return not process.is_alive(), natural_exitcode


class CaptureWorker:
    """Poll/cancel on Qt; bounded start/read/teardown stay in a controller thread.

    Constructing this worker authorizes capture only. Completion is published
    after the child has exited and process/socket handles are released. A failed
    close retains any surviving owned child for a later explicit retry.

    Fixed capture keeps its two-argument child target. Custom push-to-talk
    targets receive a finish event as their third argument. The default PTT
    child also receives an admission event, granted only after start returns.
    finish() releases sampling without acknowledging PCM before natural exit
    and cleanup.
    """

    def __init__(self, seconds, *, timeout=None, worker_target=_capture, push_to_talk=False):
        if type(push_to_talk) is not bool:
            raise ValueError("Push-to-talk capture requires an explicit boolean")
        if (type(seconds) not in (int, float) or not math.isfinite(seconds)
                or not 1 <= seconds <= 30):
            raise ValueError("Explicit capture requires 1..30 seconds")
        timeout = seconds + 5 if timeout is None else timeout
        if (type(timeout) not in (int, float) or not math.isfinite(timeout)
                or not 0.1 <= timeout <= 120):
            raise ValueError("Capture timeout must be between 0.1 and 120 seconds")
        self.cancelled = threading.Event()
        self.push_to_talk = push_to_talk
        self._finish_requested = threading.Event()
        self._intent_lock = threading.Lock()
        self._native_finish = None
        self._native_admitted = None
        self._capture_admitted = False
        self._finish_forwarded = False
        self.deadline = time.monotonic() + timeout
        self._result = None
        self._process = None
        self._channels = []
        self._natural_exitcode = None
        self._cleanup_lock = threading.Lock()
        self.thread = threading.Thread(target=self._control, args=(seconds, worker_target),
                                       name="amika-capture-controller", daemon=False)
        self.thread.start()

    @property
    def result(self):
        if (self._result is not None and self.cancelled.is_set()
                and self._result != (False, "capture_cleanup_failed")):
            return False, "capture_cancelled"
        return self._result

    @property
    def stopped(self):
        return (not self.thread.is_alive() and self._process is None and not self._channels
                and self._native_finish is None and self._native_admitted is None)

    def poll(self):
        return self.result is not None

    def cancel(self):
        with self._intent_lock:
            self.cancelled.set()

    def finish(self):
        """GUI-safe release intent only; never touches a multiprocessing handle."""
        with self._intent_lock:
            if (not self.push_to_talk or self.cancelled.is_set() or self._result is not None
                    or self._finish_requested.is_set() or time.monotonic() >= self.deadline):
                return False
            self._finish_requested.set()
            return True

    def _forward_finish(self):
        """The controller performs every native event operation off Qt."""
        if (self._finish_requested.is_set() and self._native_finish is not None
                and not self._finish_forwarded):
            self._native_finish.set()
            self._finish_forwarded = True

    def _admit_capture(self):
        """Linearize native startup against GUI release without native work in a lock.

        Release/cancel before this decision prevent capture admission. A release
        after it stops an admitted capture through the usual finish forwarding.
        GUI intent uses the same short Python lock; native event publication
        happens afterward exclusively on the controller thread.
        """
        with self._intent_lock:
            _guard(self.cancelled, self.deadline)
            self._capture_admitted = not self._finish_requested.is_set()
        self._forward_finish()
        _guard(self.cancelled, self.deadline)
        if self._capture_admitted:
            self._native_admitted.set()

    def wait(self, timeout=2.0):
        self.thread.join(timeout=max(0.0, timeout))
        return not self.thread.is_alive()

    def _release(self, timeout):
        deadline = time.monotonic() + max(0.0, timeout)
        if not self._cleanup_lock.acquire(timeout=max(0.0, deadline - time.monotonic())):
            return False
        try:
            if self._process is not None:
                try:
                    process = self._process
                    stopped = process.pid is None
                    if not stopped:
                        stopped, natural = _reap(process, max(0.0, deadline - time.monotonic()))
                        if natural is not None:
                            self._natural_exitcode = natural
                    if stopped:
                        process.close()
                        self._process = None
                except Exception:
                    pass
            for channel in tuple(self._channels):
                try:
                    channel.close()
                    self._channels.remove(channel)
                except OSError:
                    pass
            clean = self._process is None and not self._channels
            if clean:
                self._native_finish = None
                self._native_admitted = None
            return clean
        finally:
            self._cleanup_lock.release()

    def _control(self, seconds, worker_target):
        candidate, code = None, "capture_start_failed"
        try:
            _guard(self.cancelled, self.deadline)
            if self.push_to_talk and self._finish_requested.is_set():
                candidate = False, "capture_empty"
                return
            ensure_process_lifetime()
            _guard(self.cancelled, self.deadline)
            if self.push_to_talk and self._finish_requested.is_set():
                candidate = False, "capture_empty"
                return
            receiver, sender = socket.socketpair()
            self._channels.extend((receiver, sender))
            context = mp.get_context("spawn")
            arguments = sender, seconds
            if self.push_to_talk:
                self._native_finish = context.Event()
                self._forward_finish()
                arguments = sender, seconds, self._native_finish
                if worker_target is _capture:
                    worker_target = _capture_ptt
                    self._native_admitted = context.Event()
                    arguments = (*arguments, self._native_admitted)
            process = context.Process(target=worker_target, args=arguments,
                                      name="amika-dmo-capture", daemon=True)
            self._process = process
            process.start()
            if self._native_admitted is not None:
                self._admit_capture()
            sender.close()
            self._channels.remove(sender)
            code = "capture_protocol"
            payload = _receive_frame(receiver, self.cancelled, self.deadline,
                                     tick=self._forward_finish if self.push_to_talk else None)
            while process.is_alive():
                _guard(self.cancelled, self.deadline)
                if self.push_to_talk:
                    self._forward_finish()
                self.cancelled.wait(0.01)
            if process.exitcode != 0:
                raise CaptureError("capture_worker_crash")
            _guard(self.cancelled, self.deadline)
            candidate = _decode(payload, seconds)
        except CaptureError as error:
            code = error.code
        except ProcessLifetimeError as error:
            code = error.code
        except Exception:
            pass
        finally:
            if not self._release(0.6):
                code, candidate = "capture_cleanup_failed", None
            elif (code == "capture_protocol" and self._natural_exitcode not in (None, 0)):
                code = "capture_worker_crash"
            if code == "capture_cleanup_failed":
                candidate = None
            elif self.cancelled.is_set():
                code, candidate = "capture_cancelled", None
            elif time.monotonic() >= self.deadline:
                code, candidate = "capture_timeout", None
            self._result = candidate if candidate is not None else (False, code)

    def close(self, timeout=2.0):
        if self._result is None:
            self.cancel()
        deadline = time.monotonic() + max(0.0, timeout)
        self.wait(max(0.0, deadline - time.monotonic()))
        if self.thread.is_alive():
            return False
        return self._release(max(0.0, deadline - time.monotonic())) and self.stopped
