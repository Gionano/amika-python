"""Explicit bounded microphone streaming with owned native child admission."""

import base64
import binascii
from collections import deque
from dataclasses import dataclass, field
import json
import math
import multiprocessing as mp
import socket
import struct
import threading
import time

from amika.core.process_lifetime import ProcessLifetimeError, ensure_process_lifetime
from .capture_worker import CaptureError, SAMPLE_RATE, _guard, _pairs, _reap, _send_frame


MAX_FRAME_BYTES = 4096
MAX_PACKET_BYTES = 8192
MAX_PENDING_FRAMES = 64
FAILURE_CODES = frozenset({'capture_failed', 'capture_invalid_pcm', 'capture_protocol',
    'capture_timeout', 'capture_cancelled', 'capture_start_failed', 'capture_worker_crash',
    'capture_cleanup_failed', 'capture_overflow', 'ownership_failed'})


def _identity(session_id, generation):
    if (type(session_id) is not str or not session_id or len(session_id) > 128 or '\0' in session_id
            or type(generation) is not int or not 1 <= generation <= 0x7fffffff):
        raise ValueError('A bounded listening identity is required')
    try:
        if len(session_id.encode('utf-8')) > 512:
            raise ValueError('Listening identity exceeds its budget')
    except UnicodeError:
        raise ValueError('Listening identity encoding is invalid') from None


@dataclass(frozen=True)
class CaptureFrame:
    session_id: str
    generation: int
    sequence: int
    offset: int
    pcm: bytes = field(repr=False)
    nowms: float
    echo_cancelled: bool

    def __post_init__(self):
        _identity(self.session_id, self.generation)
        if (type(self.sequence) is not int or not 1 <= self.sequence <= 30 * SAMPLE_RATE
                or type(self.offset) is not int or not 0 <= self.offset < 30 * SAMPLE_RATE
                or type(self.pcm) is not bytes or not self.pcm or len(self.pcm) % 2
                or len(self.pcm) > MAX_FRAME_BYTES
                or type(self.nowms) not in (int, float) or not 0 <= self.nowms <= 1e15
                or not math.isfinite(self.nowms) or type(self.echo_cancelled) is not bool):
            raise ValueError('Capture frame exceeds the immutable PCM contract')


def _payload(value):
    payload = json.dumps(value, allow_nan=False, separators=(',', ':')).encode('utf-8')
    if not 1 <= len(payload) <= MAX_PACKET_BYTES:
        raise CaptureError('capture_protocol')
    return payload


def _encode_frame(frame):
    if type(frame) is not CaptureFrame:
        raise CaptureError('capture_protocol')
    return _payload({'version': 1, 'type': 'pcm', 'sessionId': frame.session_id,
        'generation': frame.generation, 'sequence': frame.sequence, 'offset': frame.offset,
        'pcm': base64.b64encode(frame.pcm).decode('ascii'), 'nowms': frame.nowms,
        'echoCancelled': frame.echo_cancelled})


def _encode_done(session_id, generation, sequence, offset, *, ok=True, code='capture_complete'):
    if type(ok) is not bool or (code != 'capture_complete' if ok else code not in FAILURE_CODES):
        raise CaptureError('capture_protocol')
    return _payload({'version': 1, 'type': 'done', 'sessionId': session_id, 'generation': generation,
        'sequence': sequence, 'offset': offset, 'ok': ok, 'code': code})


def _decode_packet(payload):
    if type(payload) is not bytes or not 1 <= len(payload) <= MAX_PACKET_BYTES:
        raise CaptureError('capture_protocol')
    try:
        value = json.loads(payload, object_pairs_hook=_pairs,
            parse_constant=lambda _: (_ for _ in ()).throw(ValueError()))
        if (type(value) is not dict or type(value.get('version')) is not int or value['version'] != 1
                or value.get('type') not in ('pcm', 'done')):
            raise CaptureError('capture_protocol')
        _identity(value.get('sessionId'), value.get('generation'))
        if value['type'] == 'pcm':
            if set(value) != {'version', 'type', 'sessionId', 'generation', 'sequence', 'offset',
                    'pcm', 'nowms', 'echoCancelled'} or type(value['pcm']) is not str:
                raise CaptureError('capture_protocol')
            return CaptureFrame(value['sessionId'], value['generation'], value['sequence'], value['offset'],
                base64.b64decode(value['pcm'], validate=True), value['nowms'], value['echoCancelled'])
        if (set(value) != {'version', 'type', 'sessionId', 'generation', 'sequence', 'offset', 'ok', 'code'}
                or type(value['sequence']) is not int or not 1 <= value['sequence'] <= 30 * SAMPLE_RATE + 1
                or type(value['offset']) is not int or not 0 <= value['offset'] <= 30 * SAMPLE_RATE
                or type(value['ok']) is not bool
                or (value['code'] != 'capture_complete' if value['ok'] else value['code'] not in FAILURE_CODES)):
            raise CaptureError('capture_protocol')
        return value
    except (ValueError, TypeError, KeyError, UnicodeError, RecursionError, binascii.Error):
        raise CaptureError('capture_protocol') from None


def _receive_packet(channel, cancelled, deadline, tick):
    def read(size, *, allow_eof=False):
        data = bytearray()
        while len(data) < size:
            channel.settimeout(min(.025, _guard(cancelled, deadline)))
            tick()
            try:
                chunk = channel.recv(size - len(data))
            except socket.timeout:
                continue
            if not chunk:
                if not data and allow_eof:
                    return None
                raise CaptureError('capture_protocol')
            data.extend(chunk)
        return bytes(data)
    header = read(4, allow_eof=True)
    if header is None:
        return None
    size = struct.unpack('!I', header)[0]
    if not 1 <= size <= MAX_PACKET_BYTES:
        raise CaptureError('capture_protocol')
    return read(size)


def _listen(channel, session_id, generation, seconds, finished, admitted):
    """Only this admitted child constructs the configured Voice Capture DMO."""
    from .dmo import VoiceCaptureDmo

    sequence, offset = 1, 0
    ok, code = False, 'capture_failed'
    deadline = time.monotonic() + seconds + 3
    try:
        while not finished.is_set() and not admitted.is_set():
            _guard(None, deadline)
            time.sleep(.005)
        if not finished.is_set():
            with VoiceCaptureDmo(sample_rate=SAMPLE_RATE) as dmo:
                iterator = dmo.iter_pcm(seconds, cancelled=finished.is_set, frame_samples=512)
                try:
                    for pcm in iterator:
                        if type(pcm) is not bytes or not pcm or len(pcm) % 2 or len(pcm) > MAX_FRAME_BYTES:
                            raise CaptureError('capture_invalid_pcm')
                        frame = CaptureFrame(session_id, generation, sequence, offset, pcm,
                            time.monotonic() * 1000, True)
                        _send_frame(channel, _encode_frame(frame), deadline=deadline)
                        offset += len(pcm) // 2
                        sequence += 1
                finally:
                    iterator.close()
        ok, code = True, 'capture_complete'
    except CaptureError as error:
        code = error.code if error.code in FAILURE_CODES else 'capture_failed'
    except Exception:
        code = 'capture_failed'
    try:
        _send_frame(channel, _encode_done(session_id, generation, sequence, offset, ok=ok, code=code),
                    deadline=time.monotonic() + 1)
    except (CaptureError, OSError, ValueError):
        pass
    finally:
        channel.close()


class ListeningWorker:
    """One explicit listening session; no native operation runs on the GUI thread.

    Child targets take channel, session ID, generation, duration, finish event
    and admission event. Custom fixtures must preserve the same wire protocol.
    Frame offsets count PCM16 samples. nowms is the child's monotonic sample
    arrival timestamp; queue drain never substitutes a fresh GUI timestamp.
    """

    def __init__(self, *, session_id, generation, seconds=30, worker_target=_listen):
        _identity(session_id, generation)
        if (type(seconds) not in (int, float) or not math.isfinite(seconds) or not 0 < seconds <= 30
                or not callable(worker_target)):
            raise ValueError('Explicit bounded listening is required')
        self.session_id, self.generation = session_id, generation
        self.startms = time.monotonic() * 1000
        self.deadline = time.monotonic() + seconds + 5
        self.cancelled = threading.Event()
        self._finish_requested = threading.Event()
        self._intent_lock = threading.Lock()
        self._queue_lock = threading.Lock()
        self._cleanup_lock = threading.Lock()
        self._close_lock = threading.Lock()
        self._cleanup_thread = None
        self._frames = deque()
        self._result = None
        self._process = None
        self._channels = []
        self._native_finish = self._native_admitted = None
        self._finish_forwarded = self._capture_admitted = False
        self._natural_exitcode = None
        self.thread = threading.Thread(target=self._control, args=(seconds, worker_target),
            name='amika-listening-controller', daemon=False)
        self.thread.start()

    @property
    def result(self):
        if (self._result is not None and self.cancelled.is_set()
                and self._result != (False, 'capture_cleanup_failed')):
            return False, 'capture_cancelled'
        return self._result

    @property
    def stopped(self):
        return (not self.thread.is_alive() and self._process is None and not self._channels
                and self._native_finish is None and self._native_admitted is None
                and (self._cleanup_thread is None or not self._cleanup_thread.is_alive()))

    def poll(self):
        return self.result is not None

    def drain(self):
        with self._queue_lock:
            frames = tuple(self._frames) if not self.cancelled.is_set() else ()
            self._frames.clear()
            return frames

    def finish(self):
        with self._intent_lock:
            if (self.cancelled.is_set() or self._finish_requested.is_set() or self._result is not None
                    or time.monotonic() >= self.deadline):
                return False
            self._finish_requested.set()
            return True

    def cancel(self):
        with self._intent_lock:
            self.cancelled.set()
        with self._queue_lock:
            self._frames.clear()

    def wait(self, timeout=2.0):
        deadline = time.monotonic() + max(0.0, timeout)
        self.thread.join(timeout=max(0.0, deadline - time.monotonic()))
        if self._cleanup_thread is not None:
            self._cleanup_thread.join(timeout=max(0.0, deadline - time.monotonic()))
        return (not self.thread.is_alive()
                and (self._cleanup_thread is None or not self._cleanup_thread.is_alive()))

    def _forward_finish(self):
        if self._finish_requested.is_set() and self._native_finish is not None and not self._finish_forwarded:
            self._native_finish.set()
            self._finish_forwarded = True

    def _admit_capture(self):
        # This Python-only decision linearizes against GUI finish/cancel. Native
        # publication follows outside the lock; later release stops admitted I/O.
        with self._intent_lock:
            _guard(self.cancelled, self.deadline)
            self._capture_admitted = not self._finish_requested.is_set()
        self._forward_finish()
        _guard(self.cancelled, self.deadline)
        if self._capture_admitted:
            self._native_admitted.set()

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
                self._native_finish = self._native_admitted = None
            return clean
        finally:
            self._cleanup_lock.release()

    def _control(self, seconds, target):
        candidate, code = None, 'capture_start_failed'
        sequence, offset, timestamp = 1, 0, self.startms
        try:
            _guard(self.cancelled, self.deadline)
            if self._finish_requested.is_set():
                candidate = True, 'capture_complete'
                return
            ensure_process_lifetime()
            _guard(self.cancelled, self.deadline)
            if self._finish_requested.is_set():
                candidate = True, 'capture_complete'
                return
            receiver, sender = socket.socketpair()
            self._channels.extend((receiver, sender))
            context = mp.get_context('spawn')
            self._native_finish, self._native_admitted = context.Event(), context.Event()
            process = context.Process(target=target, args=(sender, self.session_id, self.generation, seconds,
                self._native_finish, self._native_admitted), name='amika-dmo-listening', daemon=True)
            self._process = process
            process.start()
            self._admit_capture()
            sender.close()
            self._channels.remove(sender)
            code = 'capture_protocol'
            done = None
            while True:
                payload = _receive_packet(receiver, self.cancelled, self.deadline, self._forward_finish)
                if payload is None:
                    break
                value = _decode_packet(payload)
                if done is not None:
                    raise CaptureError('capture_protocol')
                if type(value) is CaptureFrame:
                    if ((value.session_id, value.generation, value.sequence, value.offset)
                            != (self.session_id, self.generation, sequence, offset)
                            or value.nowms < timestamp or value.nowms > time.monotonic() * 1000 + 250
                            or offset + len(value.pcm) // 2 > round(seconds * SAMPLE_RATE)):
                        raise CaptureError('capture_protocol')
                    _guard(self.cancelled, self.deadline)
                    with self._queue_lock:
                        if len(self._frames) >= MAX_PENDING_FRAMES:
                            self._frames.clear()
                            raise CaptureError('capture_overflow')
                        self._frames.append(value)
                    sequence += 1
                    offset += len(value.pcm) // 2
                    timestamp = value.nowms
                else:
                    if ((value['sessionId'], value['generation'], value['sequence'], value['offset'])
                            != (self.session_id, self.generation, sequence, offset)):
                        raise CaptureError('capture_protocol')
                    done = value
            if done is None:
                raise CaptureError('capture_protocol')
            while process.is_alive():
                _guard(self.cancelled, self.deadline)
                self._forward_finish()
                self.cancelled.wait(.01)
            if process.exitcode != 0:
                raise CaptureError('capture_worker_crash')
            _guard(self.cancelled, self.deadline)
            candidate = done['ok'], done['code']
        except CaptureError as error:
            code = error.code if error.code in FAILURE_CODES else 'capture_protocol'
        except ProcessLifetimeError:
            code = 'ownership_failed'
        except Exception:
            pass
        finally:
            if not self._release(.6):
                code, candidate = 'capture_cleanup_failed', None
            elif code == 'capture_protocol' and self._natural_exitcode not in (None, 0):
                code = 'capture_worker_crash'
            if code == 'capture_cleanup_failed':
                candidate = None
            elif self.cancelled.is_set():
                code, candidate = 'capture_cancelled', None
            elif time.monotonic() >= self.deadline:
                code, candidate = 'capture_timeout', None
            result = candidate if candidate is not None else (False, code)
            with self._queue_lock:
                if not result[0]:
                    self._frames.clear()
                self._result = result

    def close(self, timeout=0):
        """GUI-safe cancellation/poll; bounded joins are for post-GUI shutdown.

        Retained process cleanup always runs on an owned retry thread. A zero
        timeout never runs native termination or socket teardown on its caller.
        """
        if self._result is None:
            self.cancel()
        deadline = time.monotonic() + max(0.0, timeout)
        self.wait(max(0.0, deadline - time.monotonic()))
        if self.thread.is_alive():
            return False
        if self.stopped:
            return True
        with self._close_lock:
            if self._cleanup_thread is None or not self._cleanup_thread.is_alive():
                self._cleanup_thread = threading.Thread(target=self._release, args=(max(.6, timeout),),
                    name='amika-listening-cleanup', daemon=False)
                self._cleanup_thread.start()
        self._cleanup_thread.join(timeout=max(0.0, deadline - time.monotonic()))
        return self.stopped
