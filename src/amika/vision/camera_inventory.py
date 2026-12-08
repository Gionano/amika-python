"""Bounded camera metadata discovery for Settings and the Vision monitor."""

from collections import Counter
from hashlib import sha256
import threading


def _native_inventory():
    from PySide6.QtMultimedia import QMediaDevices
    devices = QMediaDevices.videoInputs()
    if len(devices) > 32:
        raise ValueError('Camera inventory exceeds the admission bound.')
    return tuple((device.description(), bytes(device.id())) for device in devices)


def read_camera_inventory(load=None):
    values = (load or _native_inventory)()
    if type(values) not in (tuple, list) or len(values) > 32:
        raise ValueError('A bounded camera inventory is required.')
    result, counts = [], Counter()
    for label, identity in values:
        if (type(label) is not str or not label or len(label) > 256
                or type(identity) is not bytes or not 1 <= len(identity) <= 512):
            raise ValueError('Camera metadata is invalid.')
        label.encode('utf-8')
        counts[identity] += 1
        result.append((label, identity))
    # The capture backend requires one exact native device match.
    return tuple((label, identity) for label, identity in result if counts[identity] == 1)


def camera_fingerprint(identity):
    return sha256(identity).hexdigest()


def discover_camera_choices():
    """Return labels and fingerprints for the settings form, or a discovery failure."""
    try:
        return tuple((label, camera_fingerprint(identity))
                     for label, identity in read_camera_inventory())
    except Exception:
        return None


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
            result = read_camera_inventory(self._load) if not self._cancelled.is_set() else ()
            self.result = (False, 'cancelled') if self._cancelled.is_set() else (True, result)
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
