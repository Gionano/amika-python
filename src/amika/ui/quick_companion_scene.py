"""Opt-in Qt Quick companion pane for the source-run graphics trial."""

from contextlib import ExitStack
import os
from time import monotonic_ns, perf_counter

import shiboken6
from PySide6.QtCore import QObject, QPointF, QRectF, QSize, QTimer, Qt, Signal
from PySide6.QtGui import QColor, QOpenGLContext, QPainter, QSurfaceFormat
from PySide6.QtQuick import (
    QQuickFramebufferObject, QQuickOpenGLUtils, QQuickPaintedItem, QQuickWindow,
    QSGRendererInterface,
)
from PySide6.QtWidgets import QVBoxLayout, QWidget

from amika.avatar.playback_events import validate_playback_event
from amika.avatar.render_process import _validate_textures
from amika.avatar.scene_frames import next_scene_frame_ns, scene_tick_delay_ms
from amika.avatar.snapshot import pin_snapshot
from .companion_scene import CompanionScene


PORTRAIT_WIDTH = 690
PORTRAIT_HEIGHT = 1024
MAX_PENDING_PLAYBACK_EVENTS = 32


def _avatar_bounds(area, center=None):
    if area.isEmpty():
        return QRectF()
    scale = min(area.width() / PORTRAIT_WIDTH, 1.45 * area.height() / PORTRAIT_HEIGHT)
    target = QRectF(0, 0, PORTRAIT_WIDTH * scale, PORTRAIT_HEIGHT * scale)
    if center is not None:
        target.moveCenter(QPointF(area.left() + area.width() * center.x(),
                                  area.top() + area.height() * center.y()))
    else:
        target.moveCenter(area.center())
        if target.height() > area.height():
            target.moveTop(area.top() + area.height() * .025)
    return target


class _BackgroundItem(QQuickPaintedItem):
    def __init__(self, parent):
        super().__init__(parent)
        self.image = None
        self.setOpaquePainting(True)
        self.setVisible(False)
        self.setAcceptedMouseButtons(Qt.MouseButton.NoButton)

    def paint(self, painter):
        area = self.boundingRect()
        if self.image is None:
            return
        source = QRectF(self.image.rect())
        scale = max(area.width() / source.width(), area.height() / source.height())
        if scale:
            crop = QRectF(0, 0, area.width() / scale, area.height() / scale)
            crop.moveCenter(source.center())
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            painter.drawImage(area, self.image, crop)


class _RenderState(QObject):
    """Keep Cubism, OpenGL, and swap tracking on the scene graph thread."""

    frame_presented = Signal(object)
    failed = Signal(int, str)

    def __init__(self, window):
        super().__init__(window)
        self.delegate = None
        self.pins = ExitStack()
        self.generation = None
        self.pending_frame = None
        self.sequence = 0
        self.cleanup_failed = False
        window.frameSwapped.connect(self._swapped, Qt.ConnectionType.DirectConnection)
        window.sceneGraphInvalidated.connect(self.release, Qt.ConnectionType.DirectConnection)

    def _swapped(self):
        if self.pending_frame is None:
            return
        frame, self.pending_frame = self.pending_frame, None
        self.frame_presented.emit((*frame, perf_counter()))

    def release(self):
        self.pending_frame = None
        self.generation = None
        try:
            if self.delegate is not None:
                if not QOpenGLContext.currentContext() or not self.delegate.close_renderer():
                    self.cleanup_failed = True
                    return False
                self.delegate = None
            self.pins.close()
        except Exception:
            self.cleanup_failed = True
            return False
        return True


class _AvatarRenderer(QQuickFramebufferObject.Renderer):
    def __init__(self, state):
        super().__init__()
        self._state = state
        self._generation = 0
        self._prepared_model = None
        self._model_session = 1
        self._events = []
        self._request = 0
        self._last_draw = None

    def synchronize(self, item):
        # Qt blocks the GUI thread while copying the item state.
        if self._generation != item.generation:
            self._events = []
        self._generation = item.generation
        self._prepared_model = item.prepared_model
        self._model_session = item.model_session
        self._request = item.frame_request
        if item.events:
            self._events.extend(item.events)
            item.events.clear()

    def render(self):
        from OpenGL import GL

        state = self._state
        fb = self.framebufferObject()
        try:
            if state.generation != self._generation:
                if not state.release():
                    raise RuntimeError("quick_cleanup_failed")
                state.generation = self._generation
                self._last_draw = None
                if self._prepared_model is not None:
                    from amika.avatar.compatibility_renderer import CompatibilityRenderer

                    state.pins.enter_context(pin_snapshot(self._prepared_model, writable_ancestors=True))
                    _validate_textures(self._prepared_model)
                    state.delegate = CompatibilityRenderer(
                        self._prepared_model, model_session=self._model_session)
                    state.delegate.initialize()
            delegate = state.delegate
            if delegate is not None:
                target = (self._request, fb.handle(), fb.width(), fb.height())
                if target == self._last_draw:
                    return
                for event in self._events:
                    delegate.handle_playback_event(event)
                self._events.clear()
                if not delegate.draw(fb.width(), fb.height(), framebuffer=fb.handle()):
                    raise RuntimeError("quick_render_failed")
                self._last_draw = target
                state.sequence += 1
                state.pending_frame = (
                    self._generation, state.sequence, fb.size(), delegate.gl_vendor,
                    delegate.gl_renderer,
                )
                return
        except Exception:
            state.release()
            state.generation = self._generation
            state.failed.emit(self._generation, "quick_render_failed")
        finally:
            QQuickOpenGLUtils.resetOpenGLState()
            GL.glBindFramebuffer(GL.GL_FRAMEBUFFER, fb.handle())
        GL.glDisable(GL.GL_SCISSOR_TEST)
        GL.glViewport(0, 0, fb.width(), fb.height())
        GL.glClearColor(0., 0., 0., 0.)
        GL.glClear(GL.GL_COLOR_BUFFER_BIT)


class _AvatarItem(QQuickFramebufferObject):
    def __init__(self, parent, state):
        super().__init__(parent)
        self._state = state
        self.prepared_model = None
        self.model_session = 1
        self.generation = 0
        self.frame_request = 0
        self.events = []
        self._center = None
        self._grab_offset = None
        self.setMirrorVertically(True)
        self.setKeepMouseGrab(True)
        self.setAcceptedMouseButtons(Qt.MouseButton.NoButton)

    def createRenderer(self):
        return _AvatarRenderer(self._state)

    def resize_to_parent(self):
        bounds = _avatar_bounds(self.parentItem().boundingRect(), self._center)
        self.setPosition(bounds.topLeft())
        self.setSize(bounds.size())

    def set_draggable(self, enabled):
        if enabled:
            self.setAcceptedMouseButtons(Qt.MouseButton.LeftButton)
            self.setCursor(Qt.CursorShape.OpenHandCursor)
        else:
            self.setAcceptedMouseButtons(Qt.MouseButton.NoButton)
            self.ungrabMouse()
            self._grab_offset = None
            self.unsetCursor()

    def mousePressEvent(self, event):
        point = self.mapToItem(self.parentItem(), event.position())
        self._grab_offset = point - (self.position() + self.boundingRect().center())
        self.setCursor(Qt.CursorShape.ClosedHandCursor)
        event.accept()

    def mouseMoveEvent(self, event):
        if self._grab_offset is None:
            event.ignore()
            return
        parent = self.parentItem()
        area = parent.boundingRect()
        if not area.isEmpty():
            center = self.mapToItem(parent, event.position()) - self._grab_offset
            self._center = QPointF(
                max(0., min(1., (center.x() - area.left()) / area.width())),
                max(0., min(1., (center.y() - area.top()) / area.height())),
            )
            self.resize_to_parent()
        event.accept()

    def mouseReleaseEvent(self, event):
        self.mouseUngrabEvent()
        event.accept()

    def mouseUngrabEvent(self):
        self._grab_offset = None
        if self.acceptedMouseButtons() == Qt.MouseButton.LeftButton:
            self.setCursor(Qt.CursorShape.OpenHandCursor)


class QuickCompanionScene(CompanionScene):
    """Present Cubism render textures in the chat pane at native pixel density."""

    avatar_ready = Signal()
    avatar_error = Signal(str)
    avatar_frame_presented = Signal(int, float)

    def __init__(self, paths, parent=None, *, language='en'):
        super().__init__(paths, parent, language=language)
        self.presented_frame_sequence = 0
        self.physical_frame_size = QSize()
        self.gl_vendor = ""
        self.gl_renderer = ""
        self._ready_generation = None
        self._active = False
        self._deadline_ns = None
        # Python render callbacks need the basic loop when these windows close
        # synchronously through PySide's native QWidget container.
        os.environ["QSG_RENDER_LOOP"] = "basic"
        QQuickWindow.setGraphicsApi(QSGRendererInterface.GraphicsApi.OpenGL)
        self._quick_window = QQuickWindow()
        self._quick_window.setColor(QColor('#1a1a2e'))
        format_ = QSurfaceFormat()
        format_.setVersion(3, 3)
        format_.setProfile(QSurfaceFormat.OpenGLContextProfile.CompatibilityProfile)
        format_.setOption(QSurfaceFormat.FormatOption.DeprecatedFunctions)
        self._quick_window.setFormat(format_)
        self._quick_window.sceneGraphError.connect(self._graph_error)
        self._render = _RenderState(self._quick_window)
        self._render.frame_presented.connect(self._presented, Qt.ConnectionType.QueuedConnection)
        self._render.failed.connect(self._render_failed, Qt.ConnectionType.QueuedConnection)
        content = self._quick_window.contentItem()
        content.setClip(True)
        self._background_item = _BackgroundItem(content)
        self._avatar_item = _AvatarItem(content, self._render)
        content.widthChanged.connect(self._resize_items)
        content.heightChanged.connect(self._resize_items)
        self.background_changed.connect(self._set_quick_background)
        self._container = QWidget.createWindowContainer(self._quick_window, self)
        self._container.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self._container)
        self._frame_timer = QTimer(self)
        self._frame_timer.setSingleShot(True)
        self._frame_timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._frame_timer.timeout.connect(self._tick)
        self._resize_items()

    def _resize_items(self):
        self._background_item.setSize(self._quick_window.contentItem().size())
        self._avatar_item.resize_to_parent()

    def _set_quick_background(self):
        self._background_item.image = self._background
        self._background_item.setVisible(self._background is not None)
        self._background_item.update()

    def start_avatar(self, prepared_model, *, model_session=1):
        if self._cancelled.is_set():
            return
        item = self._avatar_item
        item.prepared_model = prepared_model
        item.model_session = model_session
        item.generation += 1
        item.events.clear()
        item.set_draggable(False)
        self._active = True
        self._deadline_ns = None
        item.update()
        if self.isVisible():
            self._tick()

    def stop_avatar(self):
        self._frame_timer.stop()
        self._deadline_ns = None
        self._active = False
        self.physical_frame_size = QSize()
        item = self._avatar_item
        item.prepared_model = None
        item.generation += 1
        item.events.clear()
        item.set_draggable(False)
        item.update()

    def apply_playback_event(self, event):
        if not self._active:
            return False
        item = self._avatar_item
        try:
            event = validate_playback_event(event)
        except ValueError:
            return False
        if event.model_session != item.model_session:
            return False
        events = item.events
        if (events and event.operation == events[-1].operation == 'position'
                and event.identity == events[-1].identity):
            if event.sequence <= events[-1].sequence:
                return False
            events[-1] = event
        elif len(events) < MAX_PENDING_PLAYBACK_EVENTS:
            events.append(event)
        else:
            self._render_failed(item.generation, "quick_playback_overrun")
            return False
        return True

    def _tick(self):
        if not self._active or not self.isVisible():
            return
        now = monotonic_ns()
        if self._deadline_ns is not None and now < self._deadline_ns:
            self._frame_timer.start(scene_tick_delay_ms(self._deadline_ns, now))
            return
        if not self.window().isMinimized():
            self._avatar_item.frame_request += 1
            self._avatar_item.update()
        self._deadline_ns = next_scene_frame_ns(self._deadline_ns or now, now)
        self._frame_timer.start(scene_tick_delay_ms(self._deadline_ns, monotonic_ns()))

    def _presented(self, frame):
        generation, sequence, size, vendor, renderer, at = frame
        if not self._active or generation != self._avatar_item.generation:
            return
        self.presented_frame_sequence = sequence
        self.physical_frame_size = size
        self.gl_vendor = vendor
        self.gl_renderer = renderer
        if self._ready_generation != generation:
            self._ready_generation = generation
            self._avatar_item.set_draggable(True)
            self.avatar_ready.emit()
        self.avatar_frame_presented.emit(sequence, at)

    def _render_failed(self, generation, code):
        if self._active and generation == self._avatar_item.generation:
            self.stop_avatar()
            self.avatar_error.emit(code)

    def _graph_error(self, _error, _message):
        self._render_failed(self._avatar_item.generation, "quick_graphics_unavailable")

    def showEvent(self, event):
        super().showEvent(event)
        self._deadline_ns = None
        self._tick()

    def hideEvent(self, event):
        self._frame_timer.stop()
        super().hideEvent(event)

    def begin_close(self):
        if not self._cancelled.is_set():
            self.stop_avatar()
            self._quick_window.setPersistentGraphics(False)
            self._quick_window.setPersistentSceneGraph(False)
            self._quick_window.hide()
            self._quick_window.releaseResources()
            self._quick_window.setParent(None)
            # The container takes ownership on the C++ side, but PySide also
            # retains an owning wrapper. Detach before explicitly deleting it.
            shiboken6.delete(self._quick_window)
        super().begin_close()

    def shutdown(self, timeout=3.0):
        clean_background = super().shutdown(timeout)
        return clean_background and self._render.delegate is None and not self._render.cleanup_failed
