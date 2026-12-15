"""Present frames from the active avatar session in the companion window."""

from PySide6.QtCore import QEvent, QObject, Signal
from PySide6.QtGui import QGuiApplication

from amika.desktop.capture import set_capture_exclusion


class SceneBinding(QObject):
    status_message = Signal(str)

    def __init__(self, window, scene, session_getter, *, affinity_factory=None):
        super().__init__(window)
        self.window = window
        self.scene = scene
        self.session_getter = session_getter
        self.session = None
        self.affinity = None
        self.avatar_visible = True
        self._connections = []
        self._affinity_hwnd = None
        self._affinity_factory = affinity_factory
        if affinity_factory is None and QGuiApplication.platformName() == "windows":
            self._affinity_factory = set_capture_exclusion
        self._closed = False
        size_signal = getattr(scene, "scene_size_changed", None)
        if size_signal is not None:
            size_signal.connect(self._sync_scene_size)
        window.installEventFilter(self)
        self.bind()

    def bind(self):
        if self._closed:
            return
        session = self.session_getter() if self.session_getter is not None else None
        if session is not self.session:
            self._detach()
            self.session = session
            for name, callback in (("scene_frame_changed", self._refresh),
                                   ("presentation_target_changed", self._refresh),
                                   ("failed", self._failed)):
                signal = getattr(session, name, None)
                if signal is not None:
                    signal.connect(callback)
                    self._connections.append((signal, callback))
        self._sync_streaming()
        self._sync_scene_size()
        self._refresh()

    def set_avatar_visible(self, visible):
        self.avatar_visible = visible
        self._sync_streaming()
        self._refresh()

    def _refresh(self, *_):
        if self._closed:
            return
        image = None
        if self.avatar_visible and self._in_scene():
            image = self.session.scene_image()
            if self._affinity_hwnd is None:
                self._exclude_from_capture()
        self.scene.set_avatar_frame(image)

    def _in_scene(self):
        return getattr(self.session, "presentation_target", None) == "scene"

    def _failed(self, generation, _code):
        self._refresh()
        if (self.session is not None and self.session.generation == generation
                and getattr(self.session, "window", None) is None and self.window.isVisible()):
            self.status_message.emit(
                "Witch is unavailable. Restart Amika to try again." if self.window.language == "en"
                else "Witch tidak tersedia. Mulai ulang Amika untuk mencoba lagi.")

    def eventFilter(self, watched, event):
        if watched is self.window and not self._closed:
            kind = event.type()
            if kind in (QEvent.Type.Show, QEvent.Type.Hide, QEvent.Type.WindowStateChange):
                self._sync_streaming()
            if kind == QEvent.Type.WinIdChange or (
                    kind == QEvent.Type.Show and self.affinity is not None and not self.affinity.applied):
                self._affinity_hwnd = None
            if self._in_scene() and kind in (QEvent.Type.Show, QEvent.Type.WinIdChange):
                self._exclude_from_capture()
        return False

    def _sync_streaming(self):
        setter = getattr(self.session, "set_scene_streaming", None)
        if setter is not None:
            setter(self.avatar_visible and self.window.isVisible() and not self.window.isMinimized())

    def _sync_scene_size(self, width=None, height=None):
        if self._closed:
            return
        setter = getattr(self.session, "set_scene_size", None)
        if setter is None:
            return
        if width is None or height is None:
            desired = getattr(self.scene, "desired_scene_size", None)
            if desired is None:
                return
            width, height = desired()
        setter(width, height)

    def _exclude_from_capture(self):
        if self._affinity_factory is None or not self.window.isVisible():
            return
        hwnd = int(self.window.effectiveWinId() or 0)
        if not hwnd or hwnd == self._affinity_hwnd:
            return
        self._affinity_hwnd = hwnd
        self.affinity = self._affinity_factory(hwnd, True)
        if not self.affinity.applied:
            self.status_message.emit(
                "Capture exclusion is unavailable. Choose a capture area outside Amika."
                if self.window.language == "en"
                else "Pengecualian tangkapan tidak tersedia. Pilih area di luar Amika.")

    def _detach(self):
        setter = getattr(self.session, "set_scene_streaming", None)
        if setter is not None:
            setter(False)
        for signal, callback in self._connections:
            signal.disconnect(callback)
        self._connections.clear()
        self.session = None

    def close(self):
        if self._closed:
            return
        self._closed = True
        size_signal = getattr(self.scene, "scene_size_changed", None)
        if size_signal is not None:
            try:
                size_signal.disconnect(self._sync_scene_size)
            except (RuntimeError, TypeError):
                pass
        self.window.removeEventFilter(self)
        self._detach()
        self.scene.set_avatar_frame(None)
