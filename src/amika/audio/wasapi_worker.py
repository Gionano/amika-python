"""Nonblocking GUI boundary for a disposable native playback process."""

import multiprocessing as mp
import threading
import time
from dataclasses import dataclass

from .progressive_pcm import ProgressivePcmFeed
from .wasapi import (MAX_SECONDS, ProgressiveRenderSnapshot, RenderSnapshot, WasapiError,
                     render_progressive, render_segment, validate_pcm)
from amika.core.process_lifetime import ProcessLifetimeError, ensure_process_lifetime


@dataclass(frozen=True)
class PlaybackOutcome:
    played: bool
    reason: str
    snapshot: RenderSnapshot | ProgressiveRenderSnapshot | None = None
    hresult: int | None = None


def _render(connection, renderer, arguments, cancelled):
    """Spawn entrypoint. Only this process constructs COM audio objects."""
    try:
        snapshot = renderer(*arguments, cancelled,
                            lambda value: connection.send(("position", value)))
        outcome = PlaybackOutcome(True, "played", snapshot)
    except WasapiError as error:
        outcome = PlaybackOutcome(False, error.code, hresult=error.hresult)
    except BaseException:
        outcome = PlaybackOutcome(False, "playback_worker_failed")
    try:
        connection.send(("result", outcome))
    finally:
        connection.close()


def _reap(process, cancelled, timeout=1.1) -> bool:
    """Controller-thread cleanup, bounded even if native COM stops responding."""
    cancelled.set()
    deadline = time.monotonic() + max(0.0, timeout)
    process.join(timeout=min(0.1, max(0.0, deadline - time.monotonic())))
    if process.is_alive():
        process.terminate()
        process.join(timeout=min(0.5, max(0.0, deadline - time.monotonic())))
    if process.is_alive():
        process.kill()
        process.join(timeout=min(0.5, max(0.0, deadline - time.monotonic())))
    return not process.is_alive()


def _read_message(receiver, timeout=0.0):
    try:
        return receiver.recv() if receiver.poll(timeout) else None
    except (EOFError, BrokenPipeError):
        # Windows Connection.poll itself raises ERROR_BROKEN_PIPE after the
        # writer closes; POSIX usually reports EOF from recv instead.
        return "eof", None


class WasapiWorker:
    """One bounded segment, one owned process, and one latest immutable snapshot.

    Construct/cancel/read from Qt without waiting. Process startup, PCM transfer,
    pipe reads and process reaping happen on the controller thread. close() is
    for after the GUI event loop exits, when a bounded join is appropriate.
    """

    _feed = None

    def __init__(self, pcm: bytes, sample_rate: int, channels: int = 1):
        frames = validate_pcm(pcm, sample_rate, channels)
        self._start(render_segment, (pcm, sample_rate, channels), frames / sample_rate + 8,
                    RenderSnapshot)

    def _start(self, renderer, arguments, timeout, snapshot_type):
        self.latest: RenderSnapshot | ProgressiveRenderSnapshot | None = None
        self.result: PlaybackOutcome | None = None
        self.stopped = False
        self._process = None
        self._native_cancelled = None
        self.cancelled = threading.Event()
        self.deadline = time.monotonic() + timeout
        self.thread = threading.Thread(
            target=self._control, args=(renderer, arguments, snapshot_type),
            name="amika-wasapi-controller", daemon=False,
        )
        self.thread.start()

    def _control(self, renderer, arguments, snapshot_type):
        process = receiver = sender = native_cancelled = None
        started = False
        outcome = None
        candidate = None
        result_deadline = None
        pipe_open = True
        try:
            if self.cancelled.is_set():
                outcome = PlaybackOutcome(False, "cancelled")
                return
            ensure_process_lifetime()
            context = mp.get_context("spawn")
            receiver, sender = context.Pipe(duplex=False)
            native_cancelled = context.Event()
            self._native_cancelled = native_cancelled
            process = context.Process(
                target=_render, args=(sender, renderer, arguments, native_cancelled),
                name="amika-wasapi", daemon=True,
            )
            self._process = process
            process.start()
            started = True
            sender.close()
            sender = None
            while True:
                if self.cancelled.is_set():
                    outcome = PlaybackOutcome(False, "cancelled")
                    break
                now = time.monotonic()
                if now >= self.deadline or (result_deadline is not None and now >= result_deadline):
                    outcome = PlaybackOutcome(False, "playback_timeout")
                    break
                message = _read_message(receiver, 0.01) if pipe_open else None
                if message is not None:
                    kind, value = message
                    if kind == "position" and type(value) is snapshot_type:
                        self.latest = value
                    elif kind == "result" and isinstance(value, PlaybackOutcome):
                        candidate = value
                        result_deadline = now + 1
                    elif kind == "eof":
                        pipe_open = False
                    elif kind != "eof":
                        outcome = PlaybackOutcome(False, "playback_worker_protocol")
                        break
                if not process.is_alive():
                    # A final small message can arrive just before process exit;
                    # consume it before deciding whether the worker crashed.
                    while pipe_open:
                        message = _read_message(receiver)
                        if message is None or message[0] == "eof":
                            break
                        kind, value = message
                        if kind == "position" and type(value) is snapshot_type:
                            self.latest = value
                        elif kind == "result" and isinstance(value, PlaybackOutcome):
                            candidate = value
                    outcome = candidate if process.exitcode == 0 and candidate is not None else (
                        PlaybackOutcome(False, "playback_worker_exited")
                    )
                    break
                if not pipe_open:
                    self.cancelled.wait(0.01)
        except ProcessLifetimeError as error:
            outcome = PlaybackOutcome(False, error.code)
        except BaseException:
            outcome = PlaybackOutcome(False, "playback_worker_failed")
        finally:
            if started:
                try:
                    self.stopped = _reap(process, native_cancelled)
                    if not self.stopped:
                        outcome = PlaybackOutcome(False, "playback_cleanup_failed")
                    else:
                        process.close()
                        self._process = None
                except BaseException:
                    outcome = PlaybackOutcome(False, "playback_cleanup_failed")
            else:
                # Process.start can fail before any child exists.
                self.stopped = process is None or process.pid is None
            for connection in (receiver, sender):
                if connection is not None:
                    connection.close()
            if self.cancelled.is_set():
                outcome = PlaybackOutcome(False, "cancelled")
            if self._feed is not None and self.stopped:
                if outcome is None or not outcome.played:
                    self._feed.cancel()
                try:
                    self._feed.compact()
                except (MemoryError, ValueError):
                    outcome = PlaybackOutcome(False, "playback_cleanup_failed")
            # A success is visible only after COM cleanup and process exit.
            self.result = outcome or PlaybackOutcome(False, "playback_worker_failed")

    def cancel(self):
        self.cancelled.set()
        if self._feed is not None:
            self._feed.cancel()

    def close(self, timeout: float = 2.0) -> bool:
        self.cancel()
        deadline = time.monotonic() + max(0.0, timeout)
        self.thread.join(timeout=max(0.0, deadline - time.monotonic()))
        if self.thread.is_alive():
            return False
        if not self.stopped and self._process is not None:
            try:
                self.stopped = _reap(self._process, self._native_cancelled,
                                     max(0.0, deadline - time.monotonic()))
                if self.stopped:
                    self._process.close()
                    self._process = None
                    if self._feed is not None:
                        self._feed.compact()
            except (OSError, ValueError):
                return False
        return self.stopped


class WasapiStreamWorker(WasapiWorker):
    """One owned endpoint for a bounded, progressively supplied sentence."""

    def __init__(self, feed, before_frames, after_frames):
        if type(feed) is not ProgressivePcmFeed or any(
            type(pause) is not int or not 0 <= pause <= round(feed.sample_rate * .4)
            for pause in (before_frames, after_frames)
        ):
            raise ValueError("A PCM feed and bounded pause frames are required")
        self._feed = feed
        self._start(render_progressive, (feed, before_frames, after_frames),
                    2 * MAX_SECONDS + 8, ProgressiveRenderSnapshot)
