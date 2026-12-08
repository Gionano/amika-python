"""Windows-owned global accelerators for the native companion commands."""

from concurrent.futures import Future
import ctypes
from ctypes import wintypes
from itertools import count
import os
from threading import Thread

from PySide6.QtCore import QAbstractNativeEventFilter, QByteArray, QObject, Qt, QTimer, Signal, Slot

from .power import _EVENT_TYPES, _read_message
from .shortcut_config import BINDINGS, CONFIG_FILE_ENV, CONFIG_KEYS, load_bindings


WM_HOTKEY = 0x0312
_NOREPEAT = 0x4000
_IDS = count(0x6000)


def _read_bindings_in_background(root):
    environment = {name: os.environ.get(name) for name in (CONFIG_FILE_ENV, *(key for _, key in CONFIG_KEYS.values()))}
    result = Future()

    def read():
        if result.set_running_or_notify_cancel():
            try:
                result.set_result(load_bindings(root, environment))
            except Exception as error:
                result.set_exception(error)

    # An explicit external file may be on an offline share. This one-shot
    # reader owns no Qt object or hotkey and cannot hold up process exit.
    Thread(target=read, name='amika-shortcut-config', daemon=True).start()
    return result


def _windows_api():
    user = ctypes.WinDLL('user32', use_last_error=True)
    user.RegisterHotKey.argtypes = (wintypes.HWND, ctypes.c_int, wintypes.UINT, wintypes.UINT)
    user.RegisterHotKey.restype = wintypes.BOOL
    user.UnregisterHotKey.argtypes = (wintypes.HWND, ctypes.c_int)
    user.UnregisterHotKey.restype = wintypes.BOOL
    return user


class _HotkeyFilter(QAbstractNativeEventFilter):
    def __init__(self, owner, decoder):
        super().__init__()
        self._owner = owner
        self._decode = decoder

    def nativeEventFilter(self, event_type, message):
        if isinstance(event_type, QByteArray):
            event_type = bytes(event_type)
        if type(event_type) is not bytes or event_type not in _EVENT_TYPES:
            return False, 0
        copied = self._decode(message)
        if copied is None or copied.message != WM_HOTKEY or copied.hWnd:
            return False, 0
        owner = self._owner
        registration = owner._owned.get(copied.wParam)
        if registration is None:
            return False, 0
        modifiers, key, _ = registration
        if copied.lParam != ((key << 16) | modifiers):
            return False, 0
        owner._activate.emit(copied.wParam)
        return True, 0


class DesktopShortcuts(QObject):
    _activate = Signal(int)

    def __init__(self, app, callbacks, *, data_root=None, api=None, decoder=_read_message):
        super().__init__(app)
        self._app, self._api = app, api if api is not None else _windows_api()
        self._callbacks = callbacks
        self._owned = {}
        self._labels = {}
        self._config = self._timer = None
        self._filter = _HotkeyFilter(self, decoder)
        self._activate.connect(self._deliver, Qt.ConnectionType.QueuedConnection)
        app.installNativeEventFilter(self._filter)
        app.aboutToQuit.connect(self.close)
        if data_root is None:
            self._apply_bindings(BINDINGS)
        else:
            self._config = _read_bindings_in_background(data_root)
            self._timer = QTimer(self)
            self._timer.timeout.connect(self._poll_config)
            self._timer.start(20)

    @Slot()
    def _poll_config(self):
        if self._config is None or not self._config.done():
            return
        config, self._config = self._config, None
        self._timer.stop()
        try:
            bindings = config.result()
        except Exception:
            bindings = BINDINGS
        self._apply_bindings(bindings)

    def _apply_bindings(self, configured):
        for command, bindings in configured.items():
            if command in self._callbacks:
                self._register(command, bindings)

    def _register(self, command, bindings):
        identity = next(_IDS)
        if identity >= 0xC000:
            return
        attempted = set()
        for modifiers, key, label in bindings:
            combo = modifiers, key
            if combo in attempted or (command == 'microphone' and combo == (6, ord('M'))):
                continue
            attempted.add(combo)
            if self._api.RegisterHotKey(None, identity, modifiers | _NOREPEAT, key):
                self._owned[identity] = modifiers, key, command
                self._labels[command] = label
                return

    def label(self, command):
        return self._labels.get(command, '')

    @Slot(int)
    def _deliver(self, identity):
        entry = self._owned.get(identity)
        if entry is not None:
            self._callbacks[entry[2]]()

    @Slot()
    def close(self):
        if self._app is None:
            return
        if self._config is not None:
            self._timer.stop()
            self._config.cancel()
            self._config = None
        app, self._app = self._app, None
        owned, self._owned = self._owned, {}
        self._labels.clear()
        self._callbacks = {}
        for identity in owned:
            self._api.UnregisterHotKey(None, identity)
        app.removeNativeEventFilter(self._filter)
        app.aboutToQuit.disconnect(self.close)
        self.deleteLater()


def register_desktop_shortcuts(app, callbacks, *, data_root=None):
    if os.name != 'nt' or app.platformName() != 'windows':
        return None
    try:
        return DesktopShortcuts(app, callbacks, data_root=data_root)
    except OSError:
        return None
