"""Native companion stage. The owning chat supplies frames from its live avatar."""

from concurrent.futures import CancelledError, ThreadPoolExecutor, wait
from threading import Event

from PySide6.QtCore import QEvent, QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QImage, QPainter
from PySide6.QtWidgets import QFileDialog, QSizePolicy, QWidget

from amika.avatar.scene_frames import (
    DEFAULT_SCENE_HEIGHT, DEFAULT_SCENE_WIDTH, MAX_SCENE_HEIGHT, MAX_SCENE_WIDTH,
)
from . import scene_background


MIN_AVATAR_ZOOM = 0.35
MAX_AVATAR_ZOOM = 3.0
_ZOOM_STEP = 1.1


class CompanionScene(QWidget):
    background_changed = Signal()
    background_error = Signal(str)
    scene_size_changed = Signal(int, int)

    def __init__(self, paths, parent=None, *, language='en'):
        super().__init__(parent)
        self.setObjectName('companionScene')
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent)
        self.setMouseTracking(True)
        self._background = None
        self._avatar = QImage()
        self._avatar_center = None
        self._avatar_zoom = 1.0
        self._grab_offset = None
        self._last_scene_size = None
        self.painted_frame_observer = None
        self._dialog = None
        self.set_language(language)
        self._directory = paths.root / 'scene'
        self._cancelled = Event()
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix='amika-scene')
        self._restore = self._executor.submit(scene_background.load_background, self._directory)
        self._import = None
        self._timer = QTimer(self)
        self._timer.setInterval(30)
        self._timer.timeout.connect(self._collect)
        self._timer.start()
        self._size_timer = QTimer(self)
        self._size_timer.setSingleShot(True)
        self._size_timer.setInterval(100)
        self._size_timer.timeout.connect(self._emit_scene_size)

    def set_language(self, language):
        self._english = language != 'id'
        self.setAccessibleName('Witch scene' if self._english else 'Pemandangan Witch')

    @property
    def has_background(self):
        return self._background is not None

    def choose_background(self):
        if self._cancelled.is_set() or self._import is not None:
            return
        if self._dialog is not None:
            self._dialog.raise_()
            return
        title = 'Choose scene background' if self._english else 'Pilih latar pemandangan'
        dialog = QFileDialog(self, title)
        dialog.setFileMode(QFileDialog.FileMode.ExistingFile)
        dialog.setAcceptMode(QFileDialog.AcceptMode.AcceptOpen)
        dialog.setNameFilter('JPEG (*.jpg *.jpeg *.jfif)')
        dialog.setOption(QFileDialog.Option.DontResolveSymlinks)
        dialog.fileSelected.connect(self.import_background)
        dialog.finished.connect(self._picker_finished)
        self._dialog = dialog
        dialog.open()

    def _picker_finished(self):
        dialog, self._dialog = self._dialog, None
        if dialog is not None:
            dialog.deleteLater()

    def import_background(self, selection):
        """Queue the file explicitly selected in the picker."""
        if not selection or self._cancelled.is_set() or self._import is not None:
            return False
        self._import = self._executor.submit(
            scene_background.import_background, self._directory, selection, self._cancelled)
        self._timer.start()
        return True

    def _collect(self):
        for task in ('_restore', '_import'):
            if self._cancelled.is_set():
                return
            future = getattr(self, task)
            if future is None or not future.done():
                continue
            setattr(self, task, None)
            try:
                image = future.result()
            except CancelledError:
                continue
            except (OSError, ValueError, TypeError, RuntimeError, MemoryError):
                self.background_error.emit(
                    'Could not load the background. Choose a local JPEG and try again.'
                    if self._english else 'Latar gagal dimuat. Pilih JPEG lokal lalu coba lagi.')
            else:
                if image is None:
                    continue
                self._background = image
                self.update()
                self.background_changed.emit()
        if self._restore is None and self._import is None:
            self._timer.stop()

    def set_avatar_frame(self, image):
        """The renderer supplies owned, implicitly shared pixels on the GUI thread."""
        if self._cancelled.is_set():
            return
        previous = self._avatar_bounds()
        self._avatar = QImage(image) if image is not None else QImage()
        if self._avatar.isNull():
            self._grab_offset = None
            self.unsetCursor()
        # The isolated worker already coalesces frames. Present its latest frame
        # on arrival instead of deferring it to a second, independent paint tick.
        self.repaint(previous.united(self._avatar_bounds()).toAlignedRect())

    def reset_avatar_position(self):
        if self._avatar_center is None and self._grab_offset is None and self._avatar_zoom == 1.0:
            return
        previous = self._avatar_bounds()
        self._avatar_center = None
        self._grab_offset = None
        self._avatar_zoom = 1.0
        self.update(previous.united(self._avatar_bounds()).toAlignedRect())
        self._schedule_scene_size()

    def desired_scene_size(self):
        """Return bounded physical RGBA frame dimensions for the current pane and DPI."""
        area = QRectF(self.rect())
        if area.isEmpty():
            return DEFAULT_SCENE_WIDTH, DEFAULT_SCENE_HEIGHT
        ratio = max(1.0, float(self.devicePixelRatioF()))
        scale = min(area.width() / DEFAULT_SCENE_WIDTH, 1.45 * area.height() / DEFAULT_SCENE_HEIGHT) * self._avatar_zoom
        width = max(DEFAULT_SCENE_WIDTH, min(MAX_SCENE_WIDTH, round(DEFAULT_SCENE_WIDTH * scale * ratio)))
        height = max(DEFAULT_SCENE_HEIGHT, min(MAX_SCENE_HEIGHT, round(DEFAULT_SCENE_HEIGHT * scale * ratio)))
        return width, height

    def _schedule_scene_size(self):
        if not self._cancelled.is_set():
            self._size_timer.start()

    def _emit_scene_size(self):
        if self._cancelled.is_set():
            return
        size = self.desired_scene_size()
        if size != self._last_scene_size:
            self._last_scene_size = size
            self.scene_size_changed.emit(*size)

    def _avatar_bounds(self):
        if self._avatar.isNull():
            return QRectF()
        area = QRectF(self.rect())
        if area.isEmpty():
            return QRectF()
        frame = QRectF(self._avatar.rect())
        # The reference's desktop camera zooms to a half-body shot using
        # 1.45 scale and a -0.50 vertical offset in normalized units.
        scale = min(area.width() / frame.width(), 1.45 * area.height() / frame.height()) * self._avatar_zoom
        target = QRectF(0, 0, frame.width() * scale, frame.height() * scale)
        if self._avatar_center is not None:
            target.moveCenter(QPointF(area.left() + area.width() * self._avatar_center.x(),
                                      area.top() + area.height() * self._avatar_center.y()))
        else:
            target.moveCenter(area.center())
            if target.height() > area.height():
                target.moveTop(area.height() * .025)
        return target

    def wheelEvent(self, event):
        if self._avatar.isNull():
            super().wheelEvent(event)
            return
        delta = event.angleDelta().y() or event.pixelDelta().y()
        if not delta:
            super().wheelEvent(event)
            return
        previous = self._avatar_bounds()
        zoom = max(MIN_AVATAR_ZOOM, min(MAX_AVATAR_ZOOM, self._avatar_zoom * (_ZOOM_STEP ** (delta / 120.0))))
        if zoom != self._avatar_zoom:
            self._avatar_zoom = zoom
            self.update(previous.united(self._avatar_bounds()).toAlignedRect())
            self._schedule_scene_size()
        event.accept()

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and not self._avatar.isNull():
            bounds = self._avatar_bounds()
            point = event.position()
            if bounds.contains(point):
                self._grab_offset = point - bounds.center()
                self.setCursor(Qt.CursorShape.ClosedHandCursor)
                event.accept()
                return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self._grab_offset is not None and not self._avatar.isNull():
            area = QRectF(self.rect())
            if not area.isEmpty():
                previous = self._avatar_bounds()
                center = event.position() - self._grab_offset
                pad = max(0.0, self._avatar_zoom - 1.0) * 0.5
                self._avatar_center = QPointF(
                    max(-pad, min(1.0 + pad, (center.x() - area.left()) / area.width())),
                    max(-pad, min(1.0 + pad, (center.y() - area.top()) / area.height())),
                )
                self.update(previous.united(self._avatar_bounds()).toAlignedRect())
            event.accept()
            return
        if not self._avatar.isNull() and self._avatar_bounds().contains(event.position()):
            self.setCursor(Qt.CursorShape.OpenHandCursor)
        else:
            self.unsetCursor()
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self._grab_offset is not None:
            self._grab_offset = None
            if not self._avatar.isNull() and self._avatar_bounds().contains(event.position()):
                self.setCursor(Qt.CursorShape.OpenHandCursor)
            else:
                self.unsetCursor()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def leaveEvent(self, event):
        if self._grab_offset is None:
            self.unsetCursor()
        super().leaveEvent(event)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._schedule_scene_size()

    def showEvent(self, event):
        super().showEvent(event)
        self._schedule_scene_size()

    def event(self, event):
        if event.type() == QEvent.Type.DevicePixelRatioChange:
            self._schedule_scene_size()
        return super().event(event)

    def paintEvent(self, event):
        area = QRectF(self.rect())
        if area.isEmpty():
            return
        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            if self._background is None:
                painter.fillRect(area, QColor('#1a1a2e'))
            else:
                source = QRectF(self._background.rect())
                scale = max(area.width() / source.width(), area.height() / source.height())
                crop = QRectF(0, 0, area.width() / scale, area.height() / scale)
                crop.moveCenter(source.center())
                painter.drawImage(area, self._background, crop)
            if not self._avatar.isNull():
                painter.drawImage(self._avatar_bounds(), self._avatar, QRectF(self._avatar.rect()))
        if self.painted_frame_observer is not None and self.isVisible() and not self._avatar.isNull():
            self.painted_frame_observer(self._avatar)

    def begin_close(self):
        if not self._cancelled.is_set():
            self._cancelled.set()
            self._timer.stop()
            self._size_timer.stop()
            if self._dialog is not None:
                self._dialog.reject()
            self._executor.shutdown(wait=False, cancel_futures=True)

    def shutdown(self, timeout=3.0):
        """Drain owned background I/O within the caller's remaining shutdown budget."""
        self.begin_close()
        tasks = tuple(task for task in (self._restore, self._import) if task and not task.done())
        if tasks and wait(tasks, timeout=max(0, timeout)).not_done:
            return False
        self._executor.shutdown(wait=True)
        self._restore = self._import = None
        return True
