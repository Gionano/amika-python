"""Ordered listening IPC and native ownership fixtures without physical capture."""

from dataclasses import FrozenInstanceError, replace
import json
import os
import socket
import struct
import threading
import time
from types import SimpleNamespace

import pytest

from amika.audio import listening_worker as listening
from amika.core.process_lifetime import ProcessLifetimeError


PCM = b'\x01\x00' * 64


def _wait(predicate, seconds=3):
    deadline = time.monotonic() + seconds
    while not predicate():
        assert time.monotonic() < deadline, 'Listening fixture did not settle'
        time.sleep(.005)


def _admitted(finished, admitted):
    while not finished.is_set() and not admitted.is_set():
        time.sleep(.005)


def _send(channel, payload):
    listening._send_frame(channel, payload, deadline=time.monotonic() + 1)


def _success(channel, session_id, generation, seconds, finished, admitted):
    _admitted(finished, admitted)
    for index in range(2):
        _send(channel, listening._encode_frame(listening.CaptureFrame(session_id, generation,
            index + 1, index * 64, PCM, time.monotonic() * 1000, False)))
    _send(channel, listening._encode_done(session_id, generation, 3, 128))
    channel.close()


def _live(channel, session_id, generation, seconds, finished, admitted):
    _admitted(finished, admitted)
    _send(channel, listening._encode_frame(listening.CaptureFrame(session_id, generation,
        1, 0, PCM, time.monotonic() * 1000, False)))
    while not finished.is_set():
        time.sleep(.005)
    _send(channel, listening._encode_done(session_id, generation, 2, 64))
    channel.close()


def _overflow(channel, session_id, generation, seconds, finished, admitted):
    _admitted(finished, admitted)
    try:
        for index in range(65):
            _send(channel, listening._encode_frame(listening.CaptureFrame(session_id, generation,
                index + 1, index * 64, PCM, time.monotonic() * 1000, False)))
        _send(channel, listening._encode_done(session_id, generation, 66, 65 * 64))
    except (OSError, listening.CaptureError):
        pass
    channel.close()


def _violation(channel, session_id, generation, seconds, finished, admitted):
    _admitted(finished, admitted)
    frame = json.loads(listening._encode_frame(listening.CaptureFrame(session_id, generation,
        1, 0, PCM, time.monotonic() * 1000, False)))
    if session_id == 'bad-session':
        frame['sessionId'] = 'another-owner'
    elif session_id == 'bad-generation':
        frame['generation'] += 1
    elif session_id == 'bad-sequence':
        frame['sequence'] = 2
    elif session_id == 'bad-offset':
        frame['offset'] = 1
    elif session_id == 'bad-future':
        frame['nowms'] += 10000
    elif session_id == 'bad-old':
        frame['nowms'] = 0
    elif session_id == 'bad-echo':
        frame['echoCancelled'] = 1
    _send(channel, listening._payload(frame))
    if session_id == 'bad-replay':
        _send(channel, listening._payload(frame))
    done = listening._encode_done(session_id, generation, 2, 64)
    _send(channel, done)
    if session_id == 'bad-after-done':
        _send(channel, done)
    channel.close()


def _stall(channel, session_id, generation, seconds, finished, admitted):
    _admitted(finished, admitted)
    while True:
        time.sleep(.01)


def _done_stall(channel, session_id, generation, seconds, finished, admitted):
    _success(channel, session_id, generation, seconds, finished, admitted)
    while True:
        time.sleep(.01)


def _crash(channel, session_id, generation, seconds, finished, admitted):
    os._exit(17)


def test_actual_spawned_frames_are_immutable_ordered_and_completion_waits_for_cleanup():
    worker = listening.ListeningWorker(session_id='session', generation=1, worker_target=_success)
    try:
        assert worker.wait(3) and worker.stopped and worker.result == (True, 'capture_complete')
        frames = worker.drain()
        assert type(frames) is tuple and len(frames) == 2
        assert [(frame.sequence, frame.offset, frame.pcm) for frame in frames] == [(1, 0, PCM), (2, 64, PCM)]
        assert all((frame.session_id, frame.generation, frame.echo_cancelled) == ('session', 1, False) for frame in frames)
        assert frames[0].nowms <= frames[1].nowms
        assert frames[0].nowms >= worker.startms and 'pcm=' not in repr(frames[0])
        with pytest.raises(FrozenInstanceError):
            frames[0].sequence = 2
        assert worker._process is None and worker._channels == []
        assert worker._native_finish is None and worker._native_admitted is None
        assert worker._natural_exitcode == 0 and worker.drain() == ()
        assert not worker.finish() and worker.close(timeout=1)
    finally:
        assert worker.close(timeout=2)


def test_live_frames_arrive_before_completion_and_finish_preserves_their_timestamp():
    worker = listening.ListeningWorker(session_id='live', generation=7, worker_target=_live)
    try:
        _wait(lambda: bool(worker._frames))
        assert worker.result is None
        arrival = tuple(worker._frames)[0].nowms
        time.sleep(.025)
        frames = worker.drain()
        assert len(frames) == 1 and frames[0].nowms == arrival and frames[0].nowms < time.monotonic() * 1000
        started = time.monotonic()
        assert worker.finish() and not worker.finish()
        assert time.monotonic() - started < .1
        assert worker.wait(3) and worker.stopped and worker.result == (True, 'capture_complete')
    finally:
        assert worker.close(timeout=2)


def test_cancel_discards_queued_and_late_frames():
    worker = listening.ListeningWorker(session_id='cancel', generation=1, worker_target=_live)
    try:
        _wait(lambda: bool(worker._frames))
        worker.cancel()
        assert worker.drain() == () and not worker.finish()
        assert worker.wait(3) and worker.stopped and worker.result == (False, 'capture_cancelled')
        assert worker.drain() == ()
    finally:
        assert worker.close(timeout=2)


def test_queue_overflow_fails_and_never_silently_replaces_old_frames():
    worker = listening.ListeningWorker(session_id='overflow', generation=1, worker_target=_overflow)
    try:
        assert worker.wait(3) and worker.stopped and worker.result == (False, 'capture_overflow')
        assert worker.drain() == ()
    finally:
        assert worker.close(timeout=2)


@pytest.mark.parametrize('session_id', ['bad-session', 'bad-generation', 'bad-sequence', 'bad-offset',
    'bad-future', 'bad-old', 'bad-echo', 'bad-replay', 'bad-after-done'])
def test_stale_replayed_or_unowned_ipc_fails_closed(session_id):
    worker = listening.ListeningWorker(session_id=session_id, generation=1, worker_target=_violation)
    try:
        assert worker.wait(3) and worker.stopped and worker.result == (False, 'capture_protocol')
        assert worker.drain() == ()
    finally:
        assert worker.close(timeout=2)


def test_duration_sample_budget_rejects_otherwise_valid_frame():
    worker = listening.ListeningWorker(session_id='budget', generation=1, seconds=.001, worker_target=_violation)
    try:
        assert worker.wait(3) and worker.stopped and worker.result == (False, 'capture_protocol')
    finally:
        assert worker.close(timeout=2)


@pytest.mark.parametrize('target, expected', [(_stall, 'capture_timeout'),
    (_done_stall, 'capture_timeout'), (_crash, 'capture_worker_crash')])
def test_timeout_or_child_crash_never_acknowledges_streamed_pcm(target, expected, monkeypatch):
    receive = listening._receive_packet

    def bounded_receive(channel, cancelled, deadline, tick):
        return receive(channel, cancelled, min(deadline, time.monotonic() + .15), tick)

    if target is not _crash:
        monkeypatch.setattr(listening, '_receive_packet', bounded_receive)
    worker = listening.ListeningWorker(session_id='timeout', generation=1, worker_target=target)
    try:
        if target is not _crash:
            _wait(lambda: worker._process is not None and worker._process.pid is not None)
            worker.deadline = time.monotonic() + .15
        assert worker.wait(3) and worker.stopped and worker.result == (False, expected)
        assert worker.drain() == ()
    finally:
        assert worker.close(timeout=2)


def test_surviving_child_and_events_remain_owned_until_explicit_cleanup_retry(monkeypatch):
    original = listening._reap
    monkeypatch.setattr(listening, '_reap', lambda process, timeout: (False, None))
    worker = listening.ListeningWorker(session_id='retained', generation=1, worker_target=_live)
    try:
        _wait(lambda: worker._process is not None and worker._process.pid is not None)
        worker.cancel()
        assert worker.wait(3) and not worker.stopped
        assert worker.result == (False, 'capture_cleanup_failed') and worker.drain() == ()
        assert worker._process is not None and worker._native_finish is not None and worker._native_admitted is not None
        monkeypatch.setattr(listening, '_reap', original)
        assert worker.close(timeout=2) and worker.stopped
        assert worker.result == (False, 'capture_cleanup_failed')
    finally:
        monkeypatch.setattr(listening, '_reap', original)
        assert worker.close(timeout=2)


def test_zero_timeout_close_retries_retained_native_cleanup_off_the_gui_thread(monkeypatch):
    original = listening._reap
    monkeypatch.setattr(listening, '_reap', lambda process, timeout: (False, None))
    worker = listening.ListeningWorker(session_id='nonblocking-close', generation=1, worker_target=_live)
    entered, release = threading.Event(), threading.Event()
    identities = []
    try:
        _wait(lambda: worker._process is not None and worker._process.pid is not None)
        worker.cancel()
        assert worker.wait(3) and worker.result == (False, 'capture_cleanup_failed')

        def retry(process, timeout):
            identities.append(threading.get_ident())
            entered.set()
            assert release.wait(1)
            return original(process, timeout)

        monkeypatch.setattr(listening, '_reap', retry)
        started = time.monotonic()
        assert not worker.close(timeout=0)
        assert time.monotonic() - started < .1 and entered.wait(1)
        assert identities == [worker._cleanup_thread.ident] and identities[0] != threading.get_ident()
        assert not worker.close(timeout=0) and not worker.wait(timeout=0)
        release.set()
        assert worker.close(timeout=2) and worker.stopped
        assert len(identities) == 1 and worker.result == (False, 'capture_cleanup_failed')
    finally:
        release.set()
        monkeypatch.setattr(listening, '_reap', original)
        assert worker.close(timeout=2)


@pytest.mark.parametrize('values', [dict(session_id='', generation=1), dict(session_id='x', generation=True),
    dict(session_id='x', generation=0), dict(session_id='x', generation=1, seconds=True),
    dict(session_id='x', generation=1, seconds=31), dict(session_id='x', generation=1, seconds=float('nan')),
    dict(session_id='x\0', generation=1), dict(session_id='x', generation=1, worker_target=None)])
def test_invalid_constructor_never_starts_io(values, monkeypatch):
    monkeypatch.setattr(listening.threading, 'Thread', lambda *args, **kwargs: pytest.fail('Thread started'))
    with pytest.raises(ValueError):
        listening.ListeningWorker(**values)


@pytest.mark.parametrize('values', [dict(sequence=True), dict(sequence=0), dict(offset=-1), dict(offset=.5),
    dict(pcm=b''), dict(pcm=b'x'), dict(pcm=bytes(4098)), dict(pcm=bytearray(PCM)),
    dict(nowms=True), dict(nowms=float('nan')), dict(nowms=1 << 10000), dict(echo_cancelled=1)])
def test_frame_admission_rejects_unbounded_or_mutable_values(values):
    frame = listening.CaptureFrame('session', 1, 1, 0, PCM, 1, False)
    with pytest.raises(ValueError):
        replace(frame, **values)


@pytest.mark.parametrize('payload', [b'', b'not-json', b'{"version":1,"version":1}',
    b'{"version":1,"type":"pcm","nowms":NaN}', bytes(listening.MAX_PACKET_BYTES + 1)])
def test_malformed_protocol_is_bounded_and_safe(payload):
    with pytest.raises(listening.CaptureError) as caught:
        listening._decode_packet(payload)
    assert caught.value.code == 'capture_protocol'


def test_ownership_failure_prevents_sockets_and_native_child(monkeypatch):
    monkeypatch.setattr(listening, 'ensure_process_lifetime',
        lambda: (_ for _ in ()).throw(ProcessLifetimeError('job_assign')))
    monkeypatch.setattr(listening.socket, 'socketpair', lambda: pytest.fail('Unexpected sockets'))
    worker = listening.ListeningWorker(session_id='owner', generation=1)
    assert worker.wait(1) and worker.stopped and worker.result == (False, 'ownership_failed')
    assert worker.close(timeout=1)


def test_finish_before_start_opens_no_native_resources(monkeypatch):
    entered, release = threading.Event(), threading.Event()

    def lifetime():
        entered.set()
        assert release.wait(2)

    monkeypatch.setattr(listening, 'ensure_process_lifetime', lifetime)
    monkeypatch.setattr(listening.socket, 'socketpair', lambda: pytest.fail('Unexpected sockets'))
    worker = listening.ListeningWorker(session_id='early', generation=1)
    try:
        assert entered.wait(1) and worker.finish()
        release.set()
        assert worker.wait(1) and worker.stopped and worker.result == (True, 'capture_complete')
        assert worker.drain() == ()
    finally:
        release.set()
        assert worker.close(timeout=2)


def test_short_or_oversized_frame_header_is_rejected_before_json():
    receiver, sender = socket.socketpair()
    try:
        sender.sendall(struct.pack('!I', listening.MAX_PACKET_BYTES + 1))
        with pytest.raises(listening.CaptureError):
            listening._receive_packet(receiver, threading.Event(), time.monotonic() + 1, lambda: None)
    finally:
        receiver.close()
        sender.close()


@pytest.mark.parametrize('failure', [False, True])
def test_default_child_uses_configured_dmo_and_releases_it_before_completion(monkeypatch, failure):
    from amika.audio import dmo

    events = []

    class Dmo:
        def __init__(self, *, sample_rate):
            assert sample_rate == 16000
            events.append('configured')

        def __enter__(self):
            return self

        def iter_pcm(self, seconds, *, cancelled, frame_samples):
            assert frame_samples == 512
            try:
                yield PCM
            finally:
                events.append('stream_closed')

        def __exit__(self, *unused):
            events.append('dmo_closed')
            if failure:
                raise RuntimeError('private native cleanup')

    monkeypatch.setattr(dmo, 'VoiceCaptureDmo', Dmo)
    receiver, sender = socket.socketpair()
    finished, admitted = threading.Event(), threading.Event()
    admitted.set()
    thread = threading.Thread(target=listening._listen, args=(sender, 'default', 1, 1, finished, admitted))
    thread.start()
    try:
        packets = []
        while True:
            payload = listening._receive_packet(receiver, threading.Event(), time.monotonic() + 1, lambda: None)
            if payload is None:
                break
            assert b'private' not in payload
            packets.append(listening._decode_packet(payload))
        assert type(packets[0]) is listening.CaptureFrame and packets[0].echo_cancelled is True
        assert packets[-1]['ok'] is (not failure)
        assert packets[-1]['code'] == ('capture_failed' if failure else 'capture_complete')
        assert events == ['configured', 'stream_closed', 'dmo_closed']
    finally:
        finished.set()
        receiver.close()
        thread.join(timeout=1)
        assert not thread.is_alive()


@pytest.fixture
def delayed_start(monkeypatch):
    from amika.audio import dmo

    entered, release = threading.Event(), threading.Event()
    devices, events, processes = [], [], []

    class NativeEvent:
        def __init__(self):
            self.event = threading.Event()
            self.set_threads = []
            events.append(self)

        def is_set(self):
            return self.event.is_set()

        def set(self):
            self.set_threads.append(threading.get_ident())
            self.event.set()

    class Dmo:
        def __init__(self, *, sample_rate):
            devices.append(threading.get_ident())

        def __enter__(self):
            return self

        def iter_pcm(self, seconds, **kwargs):
            yield PCM

        def __exit__(self, *unused):
            pass

    class Process:
        def __init__(self, target, args, **kwargs):
            assert target is listening._listen and len(args) == 6
            self.target, self.args = target, args
            self.thread = None
            self.pid = None
            self.returncode = None
            self.terminated = self.closed = False
            processes.append(self)

        @property
        def exitcode(self):
            return self.returncode if not self.is_alive() else None

        def start(self):
            arguments = self.args[0].dup(), *self.args[1:]

            def child():
                try:
                    self.target(*arguments)
                finally:
                    self.returncode = -15 if self.terminated else 0

            self.thread = threading.Thread(target=child)
            self.pid = 321
            self.thread.start()
            entered.set()
            assert release.wait(2)

        def is_alive(self):
            return self.thread is not None and self.thread.is_alive()

        def join(self, timeout):
            if self.thread is not None:
                self.thread.join(timeout)

        def terminate(self):
            self.terminated = True
            self.args[4].set()

        def kill(self):
            self.terminate()

        def close(self):
            assert not self.is_alive()
            self.closed = True

    monkeypatch.setattr(dmo, 'VoiceCaptureDmo', Dmo)
    monkeypatch.setattr(listening.mp, 'get_context', lambda _: SimpleNamespace(Process=Process, Event=NativeEvent))
    return SimpleNamespace(entered=entered, release=release, devices=devices, events=events, processes=processes)


@pytest.mark.parametrize('action, result', [('finish', (True, 'capture_complete')),
    ('cancel', (False, 'capture_cancelled')), ('deadline', (False, 'capture_timeout'))])
def test_finish_cancel_or_deadline_during_blocked_start_never_constructs_capture(delayed_start, action, result):
    fixture = delayed_start
    worker = listening.ListeningWorker(session_id='delayed', generation=1)
    try:
        assert fixture.entered.wait(1) and not fixture.devices
        if action == 'finish':
            assert worker.finish() and not fixture.events[0].is_set()
        elif action == 'cancel':
            worker.cancel()
        else:
            worker.deadline = time.monotonic() - 1
            assert not worker.finish()
        assert not fixture.events[1].is_set()
        fixture.release.set()
        assert worker.wait(2) and worker.stopped and worker.result == result
        assert not fixture.devices and worker.drain() == () and not fixture.events[1].is_set()
        assert all(identity == worker.thread.ident for event in fixture.events for identity in event.set_threads)
        assert fixture.processes[0].closed
    finally:
        fixture.release.set()
        assert worker.close(timeout=2)


def test_default_capture_admission_is_granted_only_after_start_returns(delayed_start):
    fixture = delayed_start
    worker = listening.ListeningWorker(session_id='admitted', generation=1)
    try:
        assert fixture.entered.wait(1) and not fixture.devices and not fixture.events[1].is_set()
        fixture.release.set()
        assert worker.wait(2) and worker.stopped and worker.result == (True, 'capture_complete')
        frames = worker.drain()
        assert len(frames) == 1 and frames[0].pcm == PCM and frames[0].echo_cancelled
        assert len(fixture.devices) == 1
        assert fixture.events[1].set_threads == [worker.thread.ident]
    finally:
        fixture.release.set()
        assert worker.close(timeout=2)
