"""Pointer editing for the frameless Witch overlay in either render backend."""

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QColor, QGuiApplication, QPainter, QPen
from PySide6.QtOpenGLWidgets import QOpenGLWidget
from PySide6.QtWidgets import QWidget

from amika.desktop.display import DisplayError, MAX_AVATAR_EXTENT, plan_placement

from .caption_widget import OverlayCaption


_EDGE = 12
_RATIO_WIDTH, _RATIO_HEIGHT = 21, 32


def resize_bounds(origin, dx, dy, horizontal, vertical, work_area):
    x, y, width, height = origin
    _, _, available_width, available_height = work_area
    maximum = min(available_width, min(available_height, MAX_AVATAR_EXTENT) * _RATIO_WIDTH // _RATIO_HEIGHT)
    if maximum < 64:
        return origin
    minimum = min(260, maximum)
    from_height = not horizontal or vertical and abs(dy) * _RATIO_WIDTH > abs(dx) * _RATIO_HEIGHT
    requested = ((height + vertical * dy) * _RATIO_WIDTH + _RATIO_HEIGHT // 2) // _RATIO_HEIGHT if from_height else (
        width + horizontal * dx)
    new_width = max(minimum, min(maximum, requested))
    new_height = (new_width * _RATIO_HEIGHT + _RATIO_WIDTH // 2) // _RATIO_WIDTH
    if horizontal < 0:
        x += width - new_width
    elif not horizontal:
        x += (width - new_width) // 2
    if vertical < 0:
        y += height - new_height
    elif not vertical:
        y += (height - new_height) // 2
    return plan_placement((x, y, new_width, new_height), work_area)


class _EditGuide(QWidget):
    def __init__(self, parent):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.hide()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setPen(QPen(QColor('#3679b6'), 2))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRect(self.rect().adjusted(1, 1, -2, -2))
        painter.setBrush(QColor('#d2f5ff'))
        width, height = self.width(), self.height()
        for x in (5, width // 2, width - 6):
            for y in (5, height // 2, height - 6):
                if x != width // 2 or y != height // 2:
                    painter.drawRect(x - 4, y - 4, 8, 8)
        painter.drawRoundedRect(width // 2 - 18, 17, 36, 8, 3, 3)
        painter.end()


class EditableOverlay(QOpenGLWidget):
    drag_finished = Signal()

    def __init__(self):
        super().__init__()
        self._editing = False
        self._gesture = None
        self._guide = _EditGuide(self)
        self._caption = OverlayCaption(self)
        self._timer = QTimer(self)
        self._timer.setInterval(16)

    def set_scene_clock(self, enabled):
        """Transfer animation timing between the desktop and chat scene."""
        if enabled:
            self._timer.stop()
        else:
            self._timer.start()

    def grab_scene_frame(self):
        return self.grabFramebuffer()

    def set_caption(self, text):
        self._caption.set_caption(text)

    def set_edit_mode(self, enabled):
        if enabled != self._editing:
            if not enabled:
                self._finish_gesture()
                self.unsetCursor()
            self._editing = enabled
            self.setMouseTracking(enabled)
            self._guide.setGeometry(self.rect())
            self._guide.setVisible(enabled)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._guide.setGeometry(self.rect())
        self._caption.place()

    def _work_area(self, point=None):
        screen = QGuiApplication.screenAt(point) if point is not None else None
        screen = screen or self.screen()
        if screen is None:
            raise DisplayError('display_unavailable')
        rect = screen.availableGeometry()
        return rect.x(), rect.y(), rect.width(), rect.height()

    def _edges(self, point):
        x, y = point.x(), point.y()
        horizontal = -1 if x < _EDGE else 1 if x >= self.width() - _EDGE else 0
        vertical = -1 if y < _EDGE else 1 if y >= self.height() - _EDGE else 0
        return horizontal, vertical

    def _bounds(self):
        return self.x(), self.y(), self.width(), self.height()

    def mousePressEvent(self, event):
        if self._editing and event.button() == Qt.MouseButton.LeftButton:
            point = event.globalPosition().toPoint()
            self._gesture = (self._bounds(), point, self._edges(event.position().toPoint()))
            event.accept()
        else:
            super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if not self._editing:
            super().mouseMoveEvent(event)
            return
        if self._gesture is None:
            horizontal, vertical = self._edges(event.position().toPoint())
            if horizontal and vertical:
                shape = Qt.CursorShape.SizeFDiagCursor if horizontal == vertical else Qt.CursorShape.SizeBDiagCursor
            elif horizontal:
                shape = Qt.CursorShape.SizeHorCursor
            elif vertical:
                shape = Qt.CursorShape.SizeVerCursor
            else:
                shape = Qt.CursorShape.SizeAllCursor
            self.setCursor(shape)
            return
        bounds, start, edges = self._gesture
        point = event.globalPosition().toPoint()
        delta = point - start
        try:
            if delta.isNull():
                self.setGeometry(*bounds)
            elif any(edges):
                self.setGeometry(*resize_bounds(bounds, delta.x(), delta.y(), *edges, self._work_area(point)))
            else:
                self.move(bounds[0] + delta.x(), bounds[1] + delta.y())
        except DisplayError:
            pass
        event.accept()

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self._gesture is not None:
            self._finish_gesture(event.globalPosition().toPoint())
            event.accept()
        else:
            super().mouseReleaseEvent(event)

    def _finish_gesture(self, point=None):
        gesture, self._gesture = self._gesture, None
        if gesture is None or self._bounds() == gesture[0]:
            return
        try:
            bounds, area = self._bounds(), self._work_area(point)
            if bounds[2] > area[2] or bounds[3] > area[3]:
                bounds = resize_bounds(bounds, 0, 0, 1, 1, area)
            self.setGeometry(*plan_placement(bounds, area))
        except DisplayError:
            self.setGeometry(*gesture[0])
            return
        if self._bounds() != gesture[0]:
            self.drag_finished.emit()

    def reset_bounds(self):
        try:
            left, top, width, height = area = self._work_area()
            _, _, wide, high = resize_bounds((left, top, 420, 640), 0, 0, 1, 0, area)
            bounds = plan_placement((left + width - wide - 16, top + height - high - 16, wide, high), area)
        except DisplayError:
            return
        self._gesture = None
        self.setGeometry(*bounds)
        self.drag_finished.emit()
