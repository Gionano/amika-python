"""Observe Windows power broadcasts without handling or initiating OS power work."""

import ctypes
from ctypes import wintypes
import os
import weakref

from PySide6.QtCore import (
    QAbstractNativeEventFilter, QByteArray, QEvent, QObject, Qt, Signal, Slot,
)


WM_POWERBROADCAST = 0x0218
PBT_APMSUSPEND = 4
PBT_APMRESUMECRITICAL = 6
PBT_APMRESUMESUSPEND = 7
PBT_APMRESUMEAUTOMATIC = 18
_RESUME_CODES = frozenset({PBT_APMRESUMECRITICAL, PBT_APMRESUMESUSPEND,
                           PBT_APMRESUMEAUTOMATIC})
_EVENT_TYPES = frozenset({b"windows_generic_MSG", b"windows_dispatcher_MSG"})


class _MemoryInformation(ctypes.Structure):
    _fields_ = [
        ("base", ctypes.c_void_p), ("allocation_base", ctypes.c_void_p),
        ("allocation_protect", wintypes.DWORD), ("partition", wintypes.WORD),
        ("region_size", ctypes.c_size_t), ("state", wintypes.DWORD),
        ("protect", wintypes.DWORD), ("kind", wintypes.DWORD),
    ]


def _read_message(message):
    """Copy one readable MSG supplied by Qt; never dereference its lParam."""
    if os.name != "nt" or isinstance(message, (bool, str, bytes)):
        return None
    try:
        address, length = int(message), ctypes.sizeof(wintypes.MSG)
        if not 65536 <= address <= (1 << (ctypes.sizeof(ctypes.c_void_p) * 8)) - length:
            return None
        api = ctypes.WinDLL("kernel32", use_last_error=True)
        api.VirtualQuery.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t]
        api.VirtualQuery.restype = ctypes.c_size_t
        region = _MemoryInformation()
        queried = api.VirtualQuery(address, ctypes.byref(region), ctypes.sizeof(region))
        readable = region.protect & 0xFF in {0x2, 0x4, 0x8, 0x20, 0x40, 0x80}
        if (queried != ctypes.sizeof(region) or region.state != 0x1000
                or not readable or region.protect & 0x100 or region.base is None
                or not region.base <= address
                or address + length > region.base + region.region_size):
            return None
        # The native filter runs during delivery of this Qt-owned message. The
        # fixed copy retains no pointer after returning to the Windows dispatcher.
        copied = wintypes.MSG.from_buffer_copy(ctypes.string_at(address, length))
    except (OSError, TypeError, ValueError, OverflowError):
        return None
    return copied


def _decode_message(message):
    copied = _read_message(message)
    return int(copied.wParam) if copied is not None and copied.message == WM_POWERBROADCAST else None


class _PowerFilter(QAbstractNativeEventFilter):
    def __init__(self, owner, decoder):
        super().__init__()
        self._owner = weakref.ref(owner)
        self._decoder = decoder

    def nativeEventFilter(self, event_type, message):
        owner = self._owner()
        if owner is None or owner._closed:
            return False, 0
        if isinstance(event_type, QByteArray):
            event_type = bytes(event_type)
        if type(event_type) is not bytes or event_type not in _EVENT_TYPES:
            return False, 0
        try:
            code = self._decoder(message)
        except Exception:
            # External/diagnostic decoders cannot escape Qt's native callback.
            return False, 0
        if type(code) is int and code in _RESUME_CODES | {PBT_APMSUSPEND}:
            owner._broadcast.emit(code, owner._revision)
        # Observing a broadcast must never consume or approve Windows power work.
        return False, 0


class PowerEvents(QObject):
    """Retain a native filter and deliver deduplicated transitions on Qt's thread.

    Keep this object alive until close(). No signal consumer executes inside the
    Windows message callback. The injected decoder returns a power broadcast code
    or None and is intended for deterministic fixtures, not pointer substitution.
    """

    suspended = Signal()
    resumed = Signal()
    _broadcast = Signal(int, int)

    def __init__(self, app, parent=None, *, decoder=None):
        super().__init__(app if parent is None else parent)
        self._app = app
        self._closed = False
        self._revision = 0
        self._suspended = False
        self._filter = _PowerFilter(self, decoder or _decode_message)
        self._broadcast.connect(self._deliver, Qt.ConnectionType.QueuedConnection)
        app.installNativeEventFilter(self._filter)
        app.aboutToQuit.connect(self.close)
        app.destroyed.connect(self._app_destroyed)

    @property
    def closed(self):
        return self._closed

    def event(self, event):
        if event.type() == QEvent.Type.DeferredDelete:
            self.close()
        return super().event(event)

    @Slot(int, int)
    def _deliver(self, code, revision):
        if self._closed or revision != self._revision:
            return
        if code == PBT_APMSUSPEND:
            if not self._suspended:
                self._suspended = True
                self.suspended.emit()
        elif code in _RESUME_CODES and self._suspended:
            self._suspended = False
            self.resumed.emit()

    @Slot()
    def close(self):
        """Unregister without waiting and reject transitions already queued."""
        if self._closed:
            return
        self._closed = True
        self._revision += 1
        app, self._app = self._app, None
        if app is not None:
            try:
                app.removeNativeEventFilter(self._filter)
                app.aboutToQuit.disconnect(self.close)
                app.destroyed.disconnect(self._app_destroyed)
            except (RuntimeError, TypeError):
                # Qt teardown may already have invalidated the application.
                pass

    @Slot()
    def _app_destroyed(self):
        self._closed = True
        self._revision += 1
        self._app = None
