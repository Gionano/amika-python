"""Finishable owned capture fixtures; no physical microphone or provider access."""

import socket
import threading
import time
from types import SimpleNamespace

import pytest

from amika.audio import capture_worker as capture


PCM = b'\x01\x00' * 80


def _finishable(channel, seconds, finished):
    deadline = time.monotonic() + seconds
    while not finished.is_set() and time.monotonic() < deadline:
        time.sleep(.005)
    capture._send_frame(channel, capture._encode(True, PCM), deadline=time.monotonic() + 1)
    channel.close()


def _auto_cap(channel, seconds, finished):
    capture._send_frame(channel, capture._encode(True, PCM), deadline=time.monotonic() + 1)
    channel.close()


def _finish_then_stall(channel, seconds, finished):
    _finishable(channel, seconds, finished)
    while True:
        time.sleep(.01)


def _fixed(channel, seconds):
    while True:
        time.sleep(.01)


def _wait(predicate, seconds=3):
    deadline = time.monotonic() + seconds
    while not predicate():
        assert time.monotonic() < deadline, 'Owned PTT fixture did not settle'
        time.sleep(.005)


@pytest.mark.parametrize('flag', [None, 0, 1, 'true', [], {}])
def test_ptt_flag_requires_boolean_before_any_thread_or_capture(flag, monkeypatch):
    monkeypatch.setattr(capture.threading, 'Thread', lambda *args, **kwargs: pytest.fail('Thread started'))
    with pytest.raises(ValueError):
        capture.CaptureWorker(30, push_to_talk=flag)


def test_default_fixed_duration_keeps_two_argument_targets_and_finish_is_inert():
    worker = capture.CaptureWorker(1, worker_target=_fixed)
    try:
        _wait(lambda: worker._process is not None and worker._process.pid is not None)
        assert not worker.finish() and worker._native_finish is None
        worker.cancel()
        assert worker.wait(3) and worker.stopped
        assert worker.result == (False, 'capture_cancelled')
    finally:
        assert worker.close(timeout=2)


def test_ptt_release_returns_pcm_only_after_natural_exit_and_handle_cleanup():
    worker = capture.CaptureWorker(30, push_to_talk=True, worker_target=_finishable)
    try:
        _wait(lambda: worker._process is not None and worker._process.pid is not None)
        assert not worker.poll() and worker.result is None
        started = time.monotonic()
        assert worker.finish()
        assert time.monotonic() - started < .1
        assert not worker.finish()  # Release cannot replay/reset a capture.
        assert worker.wait(3) and worker.stopped
        assert worker.result == (True, PCM)
        assert worker._process is None and not worker._channels and worker._native_finish is None
        assert worker._natural_exitcode == 0 and worker.poll()
        assert not worker.finish() and worker.close(timeout=1)
        assert worker.result == (True, PCM)
    finally:
        assert worker.close(timeout=2)


def test_completed_maximum_capture_does_not_require_release():
    worker = capture.CaptureWorker(30, push_to_talk=True, worker_target=_auto_cap)
    try:
        assert worker.wait(3) and worker.stopped and worker.result == (True, PCM)
        assert not worker.finish()
    finally:
        assert worker.close(timeout=2)


def test_finish_before_child_start_captures_nothing_and_opens_no_native_event(monkeypatch):
    entered, release = threading.Event(), threading.Event()

    def lifetime():
        entered.set()
        assert release.wait(2)

    monkeypatch.setattr(capture, 'ensure_process_lifetime', lifetime)
    monkeypatch.setattr(capture.socket, 'socketpair', lambda: pytest.fail('Sockets allocated after early release'))
    monkeypatch.setattr(capture.mp, 'get_context', lambda *args: pytest.fail('Native event allocated'))
    worker = capture.CaptureWorker(30, push_to_talk=True)
    try:
        assert entered.wait(1) and worker.finish()
        release.set()
        assert worker.wait(1) and worker.stopped
        assert worker.result == (False, 'capture_empty') and not worker.finish()
    finally:
        release.set()
        assert worker.close(timeout=2)


def test_cancel_before_release_or_child_start_wins_and_launches_nothing(monkeypatch):
    entered, release = threading.Event(), threading.Event()

    def lifetime():
        entered.set()
        assert release.wait(2)

    monkeypatch.setattr(capture, 'ensure_process_lifetime', lifetime)
    monkeypatch.setattr(capture.socket, 'socketpair', lambda: pytest.fail('Sockets allocated after cancel'))
    worker = capture.CaptureWorker(30, push_to_talk=True)
    try:
        assert entered.wait(1)
        worker.cancel()
        assert not worker.finish()
        release.set()
        assert worker.wait(1) and worker.stopped and worker.result == (False, 'capture_cancelled')
    finally:
        release.set()
        assert worker.close(timeout=2)


def test_cancel_after_finish_fences_late_owned_pcm():
    worker = capture.CaptureWorker(30, push_to_talk=True, worker_target=_finishable)
    try:
        _wait(lambda: worker._process is not None and worker._process.pid is not None)
        assert worker.finish()
        worker.cancel()
        assert worker.wait(3) and worker.stopped
        assert worker.result == (False, 'capture_cancelled') and not worker.finish()
    finally:
        assert worker.close(timeout=2)


def test_late_cancel_invalidates_successful_ptt_pcm():
    worker = capture.CaptureWorker(30, push_to_talk=True, worker_target=_auto_cap)
    try:
        assert worker.wait(3) and worker.result == (True, PCM)
        worker.cancel()
        assert worker.result == (False, 'capture_cancelled')
    finally:
        assert worker.close(timeout=2)


def test_success_frame_and_finish_do_not_acknowledge_a_child_that_has_not_exited():
    worker = capture.CaptureWorker(30, push_to_talk=True, timeout=1, worker_target=_finish_then_stall)
    try:
        _wait(lambda: worker._process is not None and worker._process.pid is not None)
        assert worker.finish()
        assert worker.wait(3) and worker.stopped
        assert worker.result == (False, 'capture_timeout')
    finally:
        assert worker.close(timeout=2)


def test_deadline_wins_release_while_startup_is_still_pending(monkeypatch):
    entered, release = threading.Event(), threading.Event()

    def lifetime():
        entered.set()
        assert release.wait(2)

    monkeypatch.setattr(capture, 'ensure_process_lifetime', lifetime)
    monkeypatch.setattr(capture.socket, 'socketpair', lambda: pytest.fail('Timed-out capture allocated sockets'))
    worker = capture.CaptureWorker(30, push_to_talk=True, timeout=.1)
    try:
        assert entered.wait(1)
        _wait(lambda: time.monotonic() >= worker.deadline)
        assert not worker.finish()
        release.set()
        assert worker.wait(1) and worker.stopped and worker.result == (False, 'capture_timeout')
    finally:
        release.set()
        assert worker.close(timeout=2)


def test_close_cancels_a_live_ptt_capture_instead_of_gracefully_finishing_it():
    worker = capture.CaptureWorker(30, push_to_talk=True, worker_target=_finishable)
    try:
        _wait(lambda: worker._process is not None and worker._process.pid is not None)
        assert worker.close(timeout=2) and worker.stopped
        assert worker.result == (False, 'capture_cancelled') and not worker._finish_requested.is_set()
    finally:
        assert worker.close(timeout=2)


def test_cancelled_surviving_child_retains_native_control_for_explicit_cleanup_retry(monkeypatch):
    reap = capture._reap
    monkeypatch.setattr(capture, '_reap', lambda process, timeout: (False, None))
    worker = capture.CaptureWorker(30, push_to_talk=True, worker_target=_finishable)
    try:
        _wait(lambda: worker._process is not None and worker._process.pid is not None)
        worker.cancel()
        assert worker.wait(3) and not worker.stopped
        assert worker.result == (False, 'capture_cleanup_failed')
        assert worker._process is not None and worker._native_finish is not None
        assert not worker.finish()
        monkeypatch.setattr(capture, '_reap', reap)
        assert worker.close(timeout=2) and worker.stopped and worker._native_finish is None
        assert worker.result == (False, 'capture_cleanup_failed')
    finally:
        monkeypatch.setattr(capture, '_reap', reap)
        assert worker.close(timeout=2)


def test_gui_release_does_not_call_a_native_control_handle(monkeypatch):
    entered, release = threading.Event(), threading.Event()
    controller_thread, set_threads = [], []

    def lifetime():
        controller_thread.append(threading.get_ident())
        entered.set()
        assert release.wait(2)

    class NativeFinish:
        def set(self):
            set_threads.append(threading.get_ident())

    # Keep the controller gated so a native handle can be observed without a
    # child/device; GUI finish itself must never invoke NativeFinish.set().
    monkeypatch.setattr(capture, 'ensure_process_lifetime', lifetime)
    worker = capture.CaptureWorker(30, push_to_talk=True)
    try:
        assert entered.wait(1)
        worker._native_finish = NativeFinish()
        assert worker.finish() and set_threads == []
        release.set()
        assert worker.wait(1) and worker.stopped
        assert set_threads == [] and controller_thread[0] != threading.get_ident()
    finally:
        release.set()
        assert worker.close(timeout=2)


@pytest.mark.parametrize('event_failure', [False, True])
def test_ptt_start_failure_releases_channels_process_and_native_event(monkeypatch, event_failure):
    children = []

    class Process:
        pid = None

        def __init__(self, **kwargs):
            self.closed = False
            assert kwargs['target'] is capture._capture_ptt and len(kwargs['args']) == 4
            children.append(self)

        def start(self):
            raise OSError('private capture launch failure')

        def close(self):
            self.closed = True

    def event():
        if event_failure:
            raise OSError('private native event failure')
        return threading.Event()

    monkeypatch.setattr(capture.mp, 'get_context', lambda _: SimpleNamespace(Process=Process, Event=event))
    worker = capture.CaptureWorker(30, push_to_talk=True)
    assert worker.wait(1) and worker.stopped and worker.result == (False, 'capture_start_failed')
    assert not worker._channels and worker._native_finish is None and worker._native_admitted is None
    assert not children if event_failure else children[0].closed
    assert worker.close(timeout=1)


def test_receive_tick_forwards_finish_on_its_controller_thread_once():
    receiver, sender = socket.socketpair()
    cancelled, released = threading.Event(), threading.Event()
    set_threads = []
    worker = capture.CaptureWorker.__new__(capture.CaptureWorker)
    worker._finish_requested = released
    worker._finish_forwarded = False
    worker._native_finish = SimpleNamespace(set=lambda: set_threads.append(threading.get_ident()))
    outcome = []

    def receive():
        outcome.append(capture._receive_frame(receiver, cancelled, time.monotonic() + 1,
                                             tick=worker._forward_finish))

    thread = threading.Thread(target=receive)
    thread.start()
    try:
        released.set()
        _wait(lambda: bool(set_threads), seconds=1)
        assert set_threads == [thread.ident] and thread.ident != threading.get_ident()
        capture._send_frame(sender, capture._encode(True, PCM), deadline=time.monotonic() + 1)
        sender.close()
        thread.join(timeout=1)
        assert not thread.is_alive() and capture._decode(outcome[0], 30) == (True, PCM)
        assert len(set_threads) == 1
    finally:
        cancelled.set()
        sender.close()
        receiver.close()
        thread.join(timeout=1)


@pytest.mark.parametrize('cleanup_failure', [False, True])
def test_native_finish_returns_accumulated_pcm_only_after_dmo_cleanup(monkeypatch, cleanup_failure):
    from amika.audio import dmo

    finished, entered = threading.Event(), threading.Event()
    events = []

    class Dmo:
        def __enter__(self):
            events.append('open')
            return self

        def capture_pcm(self, seconds, *, cancelled):
            assert seconds == 30
            entered.set()
            while not cancelled():
                time.sleep(.005)
            events.append('finished')
            return PCM

        def __exit__(self, *unused):
            events.append('closed')
            if cleanup_failure:
                raise RuntimeError('private microphone cleanup')

    monkeypatch.setattr(dmo, 'VoiceCaptureDmo', Dmo)
    receiver, sender = socket.socketpair()
    thread = threading.Thread(target=capture._capture_ptt, args=(sender, 30, finished))
    thread.start()
    try:
        assert entered.wait(1)
        finished.set()
        payload = capture._receive_frame(receiver, threading.Event(), time.monotonic() + 1)
        assert events == ['open', 'finished', 'closed']
        assert capture._decode(payload, 30) == ((False, 'capture_failed') if cleanup_failure else (True, PCM))
        assert b'private' not in payload
    finally:
        finished.set()
        receiver.close()
        thread.join(timeout=1)
        assert not thread.is_alive()


def test_native_finish_already_set_never_constructs_capture_objects(monkeypatch):
    from amika.audio import dmo

    monkeypatch.setattr(dmo, 'VoiceCaptureDmo', lambda: pytest.fail('Native capture constructed'))
    finished = threading.Event()
    finished.set()
    receiver, sender = socket.socketpair()
    thread = threading.Thread(target=capture._capture_ptt, args=(sender, 30, finished))
    thread.start()
    try:
        payload = capture._receive_frame(receiver, threading.Event(), time.monotonic() + 1)
        assert capture._decode(payload, 30) == (False, 'capture_empty')
    finally:
        receiver.close()
        thread.join(timeout=1)
        assert not thread.is_alive()


@pytest.fixture
def delayed_default_ptt(monkeypatch):
    """Run the default child on an owned thread behind a blocked Process.start."""
    from amika.audio import dmo

    started, start_release = threading.Event(), threading.Event()
    events, children, devices = [], [], []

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
        def __enter__(self):
            devices.append(threading.get_ident())
            return self

        def capture_pcm(self, seconds, *, cancelled):
            return PCM

        def __exit__(self, *unused):
            pass

    class Process:
        def __init__(self, target, args, **kwargs):
            assert target is capture._capture_ptt and len(args) == 4
            self.target, self.args = target, args
            self.thread = None
            self.pid = None
            self.returncode = None
            self.terminated = False
            self.closed = False
            children.append(self)

        @property
        def exitcode(self):
            return self.returncode if not self.is_alive() else None

        def start(self):
            # A spawned socket has a separate child handle. Duplication gives
            # this thread fixture the same ownership when the controller closes
            # its sender immediately after start returns.
            child_args = (self.args[0].dup(), *self.args[1:])

            def child():
                try:
                    self.target(*child_args)
                finally:
                    self.returncode = -15 if self.terminated else 0

            self.thread = threading.Thread(target=child)
            self.pid = 321  # Fixture identity; no OS process exists.
            self.thread.start()
            started.set()
            assert start_release.wait(2), 'Delayed start fixture was not released'

        def is_alive(self):
            return self.thread is not None and self.thread.is_alive()

        def join(self, timeout):
            if self.thread is not None:
                self.thread.join(timeout)

        def terminate(self):
            self.terminated = True
            self.args[2].set()  # Let the owned fixture child unwind.

        def kill(self):
            self.terminate()

        def close(self):
            assert not self.is_alive()
            self.closed = True

    monkeypatch.setattr(dmo, 'VoiceCaptureDmo', Dmo)
    monkeypatch.setattr(capture.mp, 'get_context',
        lambda _: SimpleNamespace(Process=Process, Event=NativeEvent))
    return SimpleNamespace(started=started, release=start_release, events=events,
                           children=children, devices=devices)


@pytest.mark.parametrize('action, expected', [
    ('finish', 'capture_empty'), ('cancel', 'capture_cancelled'), ('deadline', 'capture_timeout'),
])
def test_release_cancel_or_deadline_during_blocked_start_never_constructs_dmo(
        delayed_default_ptt, action, expected):
    fixture = delayed_default_ptt
    worker = capture.CaptureWorker(30, push_to_talk=True,
                                  timeout=.1 if action == 'deadline' else 5)
    try:
        assert fixture.started.wait(1)
        assert not fixture.devices and len(fixture.events) == 2
        if action == 'finish':
            assert worker.finish()
            # The GUI has set only its Python intent. The controller remains
            # blocked in start, and the child cannot pass its admission gate.
            assert not fixture.events[0].is_set()
        elif action == 'cancel':
            worker.cancel()
        else:
            _wait(lambda: time.monotonic() >= worker.deadline)
            assert not worker.finish()
        assert not fixture.events[1].is_set() and not fixture.devices
        fixture.release.set()
        assert worker.wait(2) and worker.stopped
        assert worker.result == (False, expected) and not fixture.devices
        assert not fixture.events[1].is_set()
        assert worker._native_finish is None and worker._native_admitted is None
        assert all(identity == worker.thread.ident for event in fixture.events
                   for identity in event.set_threads)
        assert fixture.children[0].closed
    finally:
        fixture.release.set()
        assert worker.close(timeout=2)


def test_default_ptt_grants_admission_after_start_returns_and_before_native_capture(delayed_default_ptt):
    fixture = delayed_default_ptt
    worker = capture.CaptureWorker(30, push_to_talk=True)
    try:
        assert fixture.started.wait(1)
        assert not fixture.devices and not fixture.events[1].is_set()
        fixture.release.set()
        assert worker.wait(2) and worker.stopped and worker.result == (True, PCM)
        assert fixture.events[1].set_threads == [worker.thread.ident]
        assert len(fixture.devices) == 1 and worker._capture_admitted
        assert fixture.children[0].closed and worker._natural_exitcode == 0
    finally:
        fixture.release.set()
        assert worker.close(timeout=2)


def test_cancelled_default_ptt_retains_both_events_with_surviving_child(
        delayed_default_ptt, monkeypatch):
    fixture = delayed_default_ptt
    original_reap = capture._reap
    monkeypatch.setattr(capture, '_reap', lambda process, timeout: (False, None))
    worker = capture.CaptureWorker(30, push_to_talk=True)
    try:
        assert fixture.started.wait(1)
        worker.cancel()
        fixture.release.set()
        assert worker.wait(2) and not worker.stopped
        assert worker.result == (False, 'capture_cleanup_failed')
        assert worker._native_finish is fixture.events[0]
        assert worker._native_admitted is fixture.events[1]
        assert fixture.children[0].is_alive() and not fixture.devices
        monkeypatch.setattr(capture, '_reap', original_reap)
        assert worker.close(timeout=2) and worker.stopped
        assert worker._native_finish is None and worker._native_admitted is None
        assert not fixture.devices and fixture.children[0].closed
    finally:
        fixture.release.set()
        monkeypatch.setattr(capture, '_reap', original_reap)
        assert worker.close(timeout=2)
