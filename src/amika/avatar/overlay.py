"""Native transparent Qt/OpenGL feasibility window."""

import ctypes
from ctypes import wintypes
from pathlib import Path
import sys
import time

from PySide6.QtCore import QThread, Qt, Signal
from PySide6.QtGui import QOpenGLContext, QSurfaceFormat

from .binding import CubismModel
from .compatibility_renderer import CompatibilityRenderer
from .model import ModelDescriptor, ModelValidationError, validate_model
from .overlay_editor import EditableOverlay
from .physics import PreparedModel


class ModelSwitchError(RuntimeError):
    """A candidate failed while the previously selected model stayed active."""


def _selected_model(path):
    if isinstance(path, PreparedModel):
        return path.descriptor
    if isinstance(path, ModelDescriptor):
        return path
    descriptor = validate_model(path)
    # The pinned binding calls std::abort for a non-MOC3 file. Reject its known
    # fatal input before entering native code; this is not full SDK validation.
    with descriptor.references[0].open("rb") as moc:
        if moc.read(4) != b"MOC3":
            raise ModelValidationError("The selected model has no MOC3 signature.")
    return descriptor


def exclude_from_capture(hwnd: int) -> dict:
    if sys.platform != "win32":
        return {"requested": True, "applied": False, "reason": "Windows only"}
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    set_affinity = user32.SetWindowDisplayAffinity
    set_affinity.argtypes = [wintypes.HWND, wintypes.DWORD]
    set_affinity.restype = wintypes.BOOL
    get_affinity = user32.GetWindowDisplayAffinity
    get_affinity.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    get_affinity.restype = wintypes.BOOL
    succeeded = bool(set_affinity(hwnd, 0x11))  # WDA_EXCLUDEFROMCAPTURE, Win10 2004+
    error = ctypes.get_last_error() if not succeeded else 0
    value = wintypes.DWORD()
    queried = bool(get_affinity(hwnd, ctypes.byref(value)))
    return {"requested": True, "applied": succeeded and queried and value.value == 0x11,
            "affinity": value.value if queried else None, "winerror": error,
            "physical_capture_verified": False}


class AvatarOverlay(CompatibilityRenderer, EditableOverlay):
    ready = Signal()
    failed = Signal(str)
    lease_released = Signal(object)
    closed = Signal()

    def __init__(self, model_path: str | Path, *, capture_exclusion: bool = True,
                 prototype_motion: bool = False, model_session: int = 1):
        model = model_path if isinstance(model_path, PreparedModel) else _selected_model(model_path)
        super().__init__(model, prototype_motion=prototype_motion, model_session=model_session)
        self.setWindowTitle("Amika — native avatar prototype")
        self.setWindowFlags(Qt.WindowType.FramelessWindowHint |
                            Qt.WindowType.WindowStaysOnTopHint | Qt.WindowType.Tool)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        surface = QSurfaceFormat()
        surface.setAlphaBufferSize(8)
        surface.setDepthBufferSize(24)
        surface.setStencilBufferSize(8)
        surface.setVersion(3, 3)
        surface.setProfile(QSurfaceFormat.OpenGLContextProfile.CompatibilityProfile)
        # Cubism uses compatibility functions that Intel omits in a forward-compatible context.
        surface.setOption(QSurfaceFormat.FormatOption.DeprecatedFunctions)
        self.setFormat(surface)
        self.resize(420, 620)
        self.capture_exclusion = capture_exclusion
        self.capture_status = {"requested": False, "applied": False}
        self._timer.timeout.connect(self.update)

    def initializeGL(self):
        if self._closing or self.render_error:
            return
        try:
            context = self.context()
            if context is None or not context.isValid():
                raise RuntimeError("The avatar OpenGL context is unavailable.")
            if context is not self._gl_context:
                context.aboutToBeDestroyed.connect(self._context_about_to_destroy)
            self.initialize()
            self.model.resize(round(self.width() * self.devicePixelRatioF()),
                              round(self.height() * self.devicePixelRatioF()))
            if self.capture_exclusion:
                self.capture_status = exclude_from_capture(int(self.winId()))
            self._started = self._previous = time.perf_counter()
            self._timer.start()
            self.ready.emit()
        except Exception as error:
            self.render_error = type(error).__name__
            self.failed.emit("The native avatar could not initialize. See the prototype report.")

    def resizeGL(self, width: int, height: int):
        if self.model and not self.render_error and self.check_context(current=True):
            ratio = self.devicePixelRatioF()
            self.model.resize(round(width * ratio), round(height * ratio))

    def paintGL(self):
        if not self.model or self.render_error or self._closing:
            return
        try:
            if not self.check_context(current=True):
                return
            ratio = self.devicePixelRatioF()
            width, height = round(self.width() * ratio), round(self.height() * ratio)
            if self.draw(width, height, framebuffer=self.defaultFramebufferObject()):
                return
        except Exception as error:
            self.render_error = type(error).__name__
        self._timer.stop()
        self.failed.emit("context_lost" if self.render_error == "context_lost" else
                         "The native renderer stopped. See the prototype report.")

    def switch_model(self, model_path: str | Path):
        """Replace a model within this window's SDK and GL lifetime.

        PreparedModel arguments have already completed off-thread preparation and
        isolated native preflight. Direct paths remain a synchronous probe API.
        The binding's final native resource load must use this GUI/GL context.
        Recoverable load errors leave the current model and its pose intact;
        a native process abort/access violation cannot be caught by Python.
        """
        if QThread.currentThread() != self.thread():
            raise RuntimeError("Native models must be switched on the GUI thread.")
        if not self._owns_sdk or self.model is None or self.render_error:
            raise RuntimeError("The native avatar is not ready to switch models.")
        # Validate before changing the timer, OpenGL state, or active selection.
        descriptor = _selected_model(model_path)
        was_running = self._timer.isActive()
        self._timer.stop()
        candidate = None
        failure = None
        prepared = model_path if isinstance(model_path, PreparedModel) else None
        try:
            self.makeCurrent()
            context = self.context()
            if context is None or not context.isValid() or QOpenGLContext.currentContext() != context:
                raise RuntimeError("The avatar OpenGL context is unavailable.")
            # The public SDK check is safe to call through the loaded model and
            # accepts an absolute candidate path. No native pointers are read.
            if (not isinstance(model_path, (PreparedModel, ModelDescriptor))
                    and not self.model.native.HasMocConsistencyFromFile(str(descriptor.references[0]))):
                raise ModelValidationError("The selected model failed the SDK consistency check.")
            candidate = CubismModel(descriptor, self.module)
            candidate.resize(round(self.width() * self.devicePixelRatioF()),
                             round(self.height() * self.devicePixelRatioF()))
            motion, playback = self._prepare_playback(candidate, prepared, self._playback.model_session + 1)
        except Exception as error:
            failure = type(error).__name__
            # Release constructor frames/native objects while GL is current.
            error.__traceback__ = None
            if candidate is not None:
                try:
                    candidate.close()
                except Exception as cleanup_error:
                    self.resource_cleanup_error = type(cleanup_error).__name__
                    cleanup_error.__traceback__ = None
                candidate = None
            self.switch_failures += 1
            self.switch_error = failure
        else:
            previous = self.model
            previous_lease = self._prepared_lease
            self.model = candidate
            self._try_cleanup(self._close_playback)
            self._motion = motion
            self._playback = playback
            self._playback_event_count = 0
            self._playback_emotion = "netral"
            self._playback_expression = self._manual_expression = None
            self._prepared_lease = prepared
            self.descriptor = descriptor
            self.pose = {}
            self.frame_count = 0
            self._samples = []
            self._started = time.perf_counter()
            self.model_generation += 1
            self.switch_error = None
            try:
                previous.close()
            except Exception as cleanup_error:
                # The new model is already usable. Report retirement trouble
                # separately instead of pretending the old model can roll back.
                self.resource_cleanup_error = type(cleanup_error).__name__
                cleanup_error.__traceback__ = None
            finally:
                previous = None
                if previous_lease is not None:
                    self.lease_released.emit(previous_lease)
        finally:
            self._try_cleanup(self.doneCurrent)
            self._previous = time.perf_counter()
            if was_running and not self.resource_cleanup_error:
                self._timer.start()
        if failure:
            raise ModelSwitchError("The candidate avatar could not load; the current avatar was retained.")
        self.update()
        return self.model_generation

    def report(self) -> dict:
        return {**super().report(),
                "device_pixel_ratio": self.devicePixelRatioF(),
                "logical_size": [self.width(), self.height()],
                "framebuffer": int(self.defaultFramebufferObject()),
                "alpha_buffer_bits": self.format().alphaBufferSize(),
                "capture_exclusion": self.capture_status}

    def closeEvent(self, event):
        self._closing = True
        self._timer.stop()
        self._try_cleanup(self._close_playback)
        self._dispose_native()
        super().closeEvent(event)
        if self._prepared_lease is not None and self.model is None:
            lease, self._prepared_lease = self._prepared_lease, None
            self.lease_released.emit(lease)
        self.closed.emit()

    def check_context(self, *, current=False):
        """Detect unusable contexts before any SDK/GL operation."""
        if self._closing or self.render_error == "context_lost":
            return False
        try:
            context = self.context()
            valid = context is not None and context.isValid()
            if current:
                valid = valid and QOpenGLContext.currentContext() == context
        except RuntimeError:
            valid = False
        if not valid and self._owns_sdk:
            self._context_about_to_destroy()
        return bool(valid)

    def _context_about_to_destroy(self):
        if self._closing or self.render_error:
            return
        self._timer.stop()
        self.render_error = "context_lost"
        # Qt emits this before a normal context teardown. Release while it is
        # still usable; an already-invalid context retains native ownership
        # until the isolated process exits, without calling unsafe GL code.
        self._dispose_native()
        self.failed.emit("context_lost")

    def _dispose_native(self):
        if self._owns_sdk:
            try:
                self.makeCurrent()
                context = self.context()
                if (context is None or not context.isValid()
                        or QOpenGLContext.currentContext() != context):
                    self.resource_cleanup_error = self.resource_cleanup_error or "ContextUnavailable"
                    return
                self._release_native()
            except Exception as error:
                self.resource_cleanup_error = type(error).__name__
                error.__traceback__ = None
            finally:
                self._try_cleanup(self.doneCurrent)
