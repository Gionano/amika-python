"""Serial renderer preference requests with off-thread filesystem ownership."""

from collections import deque
from collections.abc import Mapping
from copy import deepcopy
from dataclasses import dataclass
import math
from pathlib import Path
import time

from PySide6.QtCore import QObject, QTimer, Signal

from amika.avatar.file_worker import AvatarFileTask, CODES
from amika.avatar.renderer_selection import renderer_selection


@dataclass(frozen=True)
class _Request:
    operation: str
    generation: int
    args: tuple


class RendererPreferences(QObject):
    """Poll one owned child at a time; preserve every explicit save's order."""

    loaded = Signal(object)
    saved = Signal(object)
    prepared = Signal(object)
    failed = Signal(str)

    def __init__(self, root, parent=None, *, filetask_factory=AvatarFileTask,
                 timeout=60.0, poll_interval=15, clock=time.monotonic):
        super().__init__(parent)
        if (type(timeout) not in (int, float) or not math.isfinite(timeout)
                or not 0.1 <= timeout <= 120):
            raise ValueError("Renderer preference timeout must be between 0.1 and 120 seconds")
        if type(poll_interval) is not int or not 1 <= poll_interval <= 1000:
            raise ValueError("Renderer preference polling must be between 1 and 1000 milliseconds")
        self.root = Path(root)
        if not self.root.is_absolute() or ".." in self.root.parts:
            raise ValueError("Renderer preferences require an explicit absolute data directory")
        self._factory = filetask_factory
        self._timeout = timeout
        self._clock = clock
        self._queue = deque()
        self._active = None
        self._task = None
        self._task_fault = False
        self._generation = 0
        self._polling = False
        self.closed = False
        self.timer = QTimer(self)
        self.timer.setInterval(poll_interval)
        self.timer.timeout.connect(self._poll)

    @property
    def busy(self):
        """Include cancelled tasks until their child and channels are released."""
        return self._task is not None or bool(self._queue)

    def read(self):
        return self._enqueue("renderer_read", (self.root,))

    def save(self, selection):
        return self._enqueue("renderer_save", (self.root, renderer_selection(selection)))

    def prepare(self, selection):
        return self._enqueue("renderer_prepare", (renderer_selection(selection),))

    def _enqueue(self, operation, args):
        if self.closed:
            raise RuntimeError("The renderer preference controller is closed")
        self._generation += 1
        request = _Request(operation, self._generation, deepcopy(args))
        # Any newer request fences replaceable results. Saves remain ordered,
        # including when a read arrives while a save still owns its worker.
        self._queue = deque(item for item in self._queue
                            if item.operation == "renderer_save")
        self._queue.append(request)
        if self._active is not None and self._active.operation != "renderer_save":
            self._cancel_task()
        self.timer.start()
        self._poll()
        return request.generation

    def cancel(self):
        """Invalidate inspection requests while preserving explicit save work."""
        self._generation += 1
        self._queue = deque(item for item in self._queue
                            if item.operation == "renderer_save")
        if self._active is not None and self._active.operation != "renderer_save":
            self._cancel_task()
        if not self.closed:
            self._poll()

    def _cancel_task(self):
        if self._task is not None:
            try:
                self._task.cancel()
            except Exception:
                # Even a faulty adapter remains owned until stopped is proven.
                self._task_fault = True

    def _current(self, request):
        return (not self.closed and (request.operation == "renderer_save"
                                    or request.generation == self._generation))

    def _finish(self, request, result, fault):
        if not self._current(request):
            return
        if fault:
            self.failed.emit("worker_failed")
            return
        if getattr(result, "valid", False) is not True:
            code = getattr(result, "code", "worker_failed")
            self.failed.emit(code if type(code) is str and code in CODES else "worker_failed")
            return
        try:
            if result.code != "ok" or not isinstance(result.value, Mapping):
                raise ValueError("Invalid renderer preference result")
            selected = renderer_selection(result.value)
        except (ValueError, TypeError, AttributeError, RecursionError):
            self.failed.emit("worker_protocol")
            return
        signal = {"renderer_read": self.loaded, "renderer_save": self.saved,
                  "renderer_prepare": self.prepared}[request.operation]
        signal.emit(deepcopy(selected))

    def _poll(self):
        if self.closed or self._polling:
            return
        self._polling = True
        try:
            task = self._task
            if task is not None:
                try:
                    stopped = task.stopped
                except Exception:
                    self._task_fault = True
                    self._cancel_task()
                    return
                if not stopped:
                    return
                try:
                    result = task.result if task.poll() else None
                except Exception:
                    result = None
                    self._task_fault = True
                # A stopped worker cannot produce a later result. Retire it
                # before signals so reentrant slots can safely queue more work.
                request, fault = self._active, self._task_fault
                self._active = self._task = None
                self._task_fault = False
                self._finish(request, result, fault)
            if not self.closed and self._task is None and self._queue:
                request = self._queue.popleft()
                try:
                    task = self._factory(request.operation, deepcopy(request.args),
                                         timeout=self._timeout)
                except Exception:
                    if self._current(request):
                        self.failed.emit("worker_failed")
                else:
                    self._active, self._task = request, task
                    if self.closed or not self._current(request):
                        self._cancel_task()
        finally:
            self._polling = False
            if not self.closed and self.busy:
                self.timer.start()
            else:
                self.timer.stop()

    def close(self):
        """Nonblocking GUI close; shutdown performs joins after Qt exits."""
        self.closed = True
        self._generation += 1
        self._queue.clear()
        self.timer.stop()
        self._cancel_task()

    def shutdown(self, timeout=3.0):
        """Bounded worker cleanup after Qt's event loop; retain failed owners."""
        if (type(timeout) not in (int, float) or not math.isfinite(timeout)
                or not 0 <= timeout <= 120):
            raise ValueError("Renderer preference shutdown must be between 0 and 120 seconds")
        deadline = self._clock() + timeout
        self.close()
        task = self._task
        if task is None:
            return True
        try:
            task.close(max(0.0, deadline - self._clock()))
            stopped = task.stopped
        except Exception:
            return False
        if stopped:
            self._active = self._task = None
            self._task_fault = False
        return bool(stopped)
