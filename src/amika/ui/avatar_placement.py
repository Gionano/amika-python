"""GUI ownership of monitor observations and background placement I/O."""

from concurrent.futures import ThreadPoolExecutor, TimeoutError
import time

from PySide6.QtCore import QObject, QTimer, Signal

from amika.core.files import StorageError
from amika.desktop.avatar_placement import (capture_placement, monitors, read_placement,
                                             restore_placement, save_placements)
from amika.desktop.display import DisplayError, MAX_MONITORS


class AvatarPlacement(QObject):
    loaded = Signal()

    def __init__(self, path, parent, *, inventory=monitors):
        super().__init__(parent)
        self.path, self.inventory = path, inventory
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix='amika-placement')
        self._read = self._executor.submit(read_placement, path)
        self._write = None
        self._pending = {}
        self._deadline = time.monotonic() + 1.0
        self._saved = (None, {})
        self.is_loaded = self.closed = False
        self.timer = QTimer(self)
        self.timer.setInterval(20)
        self.timer.timeout.connect(self._poll)
        self.timer.start()

    def restore(self):
        try:
            return restore_placement(self._saved, *self.inventory())
        except (DisplayError, RuntimeError, AttributeError):
            return None

    def save(self, geometry):
        if self.closed:
            return
        try:
            areas, _ = self.inventory()
            record = capture_placement(geometry, areas)
        except (DisplayError, RuntimeError, AttributeError):
            return
        if record is not None:
            key, bounds = record
            self._pending.pop(key, None)
            self._pending[key] = bounds
            if len(self._pending) > MAX_MONITORS:
                del self._pending[next(iter(self._pending))]
            self._flush()
            self.timer.start()

    def _flush(self):
        if self._write is not None and not self._write.done():
            return
        if self._pending:
            updates, self._pending = self._pending, {}
            self._write = self._executor.submit(save_placements, self.path, updates)

    def _poll(self):
        if not self.is_loaded and (self._read.done() or time.monotonic() >= self._deadline):
            if self._read.done():
                try:
                    self._saved = self._read.result()
                except (StorageError, ValueError, RecursionError):
                    pass
            self.is_loaded = True
            self.loaded.emit()
        if self.closed:
            return
        self._flush()
        if self.is_loaded and not self._pending and (self._write is None or self._write.done()):
            self.timer.stop()

    def close(self):
        self.closed = True
        self.timer.stop()

    def shutdown(self, timeout):
        self.close()
        deadline = time.monotonic() + timeout
        self._flush()
        while True:
            try:
                (self._write or self._read).result(timeout=max(0, deadline - time.monotonic()))
            except TimeoutError:
                return False
            except (StorageError, ValueError, RecursionError):
                pass
            if not self._pending:
                self._executor.shutdown(wait=True)
                return True
            self._flush()
