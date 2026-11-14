"""Explicit camera metadata discovery on an owned cancellable delivery thread."""

import threading


def _native_inventory():
    from PySide6.QtMultimedia import QMediaDevices
    devices = QMediaDevices.videoInputs()
    if len(devices) > 32:
        raise ValueError('Camera inventory exceeds the admission bound.')
    return tuple((device.description(), bytes(device.id())) for device in devices)


class CameraInventoryWorker:
    def __init__(self, load=None):
        self._load = load or _native_inventory
        self._cancelled = threading.Event()
        self._stopped = threading.Event()
        self.result = None
        self._thread = threading.Thread(target=self._run, name='amika-camera-inventory', daemon=False)
        self._thread.start()

    @property
    def stopped(self):
        return self._stopped.is_set() and not self._thread.is_alive()

    def _run(self):
        try:
            values = self._load() if not self._cancelled.is_set() else ()
            if type(values) not in (tuple, list) or len(values) > 32:
                raise ValueError('A bounded camera inventory is required.')
            result = []
            for label, identity in values:
                if (type(label) is not str or not label or len(label) > 256
                        or type(identity) is not bytes or not 1 <= len(identity) <= 512):
                    raise ValueError('Camera metadata is invalid.')
                label.encode('utf-8')
                result.append((label, identity))
            self.result = (False, 'cancelled') if self._cancelled.is_set() else (True, tuple(result))
        except Exception:
            self.result = (False, 'unavailable')
        finally:
            self._stopped.set()

    def cancel(self):
        self._cancelled.set()

    def close(self, timeout=0):
        self.cancel()
        if timeout > 0:
            self._thread.join(timeout)
        return self.stopped
