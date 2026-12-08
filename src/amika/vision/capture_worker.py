"""Explicit native visual capture with bounded delivery and retained owners."""

import math
import threading
import time

from .contracts import (DEFAULT_JPEG_QUALITY, MAX_JPEG_HEIGHT, MAX_JPEG_WIDTH, CaptureFrame,
                        finite, valid_counter, valid_identity)
from .image import camera_image, encode_image, image_dimensions, validate_jpeg_options


FAILURE_CODES = frozenset({'capture_failed', 'capture_invalid_image', 'capture_start_failed',
    'capture_cancelled', 'capture_device_failed', 'capture_device_unavailable',
    'capture_cleanup_failed', 'capture_clock_invalid'})


class CaptureError(RuntimeError):
    def __init__(self, code):
        self.code = code if code in FAILURE_CODES else 'capture_failed'
        super().__init__(self.code)


def _selection(source, selection):
    if source == 'screen':
        from amika.desktop.capture import _bounds
        return _bounds(selection)
    if source == 'webcam':
        if type(selection) is str:
            if not selection or len(selection) > 1024 or len(selection) % 2:
                raise ValueError('Choose an explicit bounded camera ID')
            try:
                selection = bytes.fromhex(selection)
            except ValueError:
                raise ValueError('Camera IDs must be hexadecimal bytes') from None
        if type(selection) is not bytes or not 1 <= len(selection) <= 512:
            raise ValueError('Choose an explicit bounded camera ID')
        return selection
    raise ValueError('Choose the screen or webcam source')


class _ScreenBackend:
    def __init__(self, selection):
        self.selection = selection

    def run(self, cancelled, publish, interval_ms, clock):
        from amika.desktop.capture import CaptureError as DesktopError, capture_crop
        while not cancelled.is_set():
            captured = clock()
            try:
                raw = capture_crop(self.selection)
            except DesktopError as error:
                raise CaptureError('capture_cleanup_failed' if error.code in
                    ('capture_cleanup_failed', 'capture_cleanup_pending') else 'capture_failed') from None
            if not cancelled.is_set():
                publish(raw, captured)
            cancelled.wait(interval_ms / 1000)

    def close(self):
        from amika.desktop.capture import retry_capture_cleanup
        return retry_capture_cleanup()


class _WebcamBackend:
    def __init__(self, selection):
        self.selection = selection
        self.owner = None

    def run(self, cancelled, publish, interval_ms, clock):
        from PySide6.QtCore import QCoreApplication, QEventLoop, QObject, QTimer, Qt, Slot
        from PySide6.QtMultimedia import QCamera, QMediaCaptureSession, QMediaDevices, QVideoFrame, QVideoSink

        if QCoreApplication.instance() is None or cancelled.is_set():
            if cancelled.is_set():
                return
            raise CaptureError('capture_start_failed')
        def selected_devices():
            return [device for device in QMediaDevices.videoInputs()
                    if bytes(device.id()) == self.selection]

        devices = selected_devices()
        if cancelled.is_set():
            return
        if len(devices) != 1:
            raise CaptureError('capture_device_unavailable')
        formats = []
        for value in devices[0].videoFormats():
            size = value.resolution()
            try:
                image_dimensions(size.width(), size.height())
            except ValueError:
                continue
            formats.append(value)
        if not formats:
            raise CaptureError('capture_device_unavailable')
        if cancelled.is_set():
            return
        suitable = [value for value in formats if value.resolution().width() <= MAX_JPEG_WIDTH
                    and value.resolution().height() <= MAX_JPEG_HEIGHT]
        chosen = max(suitable or formats,
                     key=lambda value: value.resolution().width() * value.resolution().height())
        loop = QEventLoop()
        backend = self

        class Owner(QObject):
            def __init__(self):
                super().__init__()
                backend.owner = self
                self.camera = self.session = self.sink = self.timer = self.inventory = None
                self.lock = threading.Lock()
                self.latest = None
                self.failed = None
                self.next_frame = -math.inf
                self.first_frame_deadline = time.monotonic() + 10
                self.received = False
                self.retired = False
                if cancelled.is_set():
                    return
                self.camera = QCamera(devices[0], self)
                self.camera.setCameraFormat(chosen)
                if cancelled.is_set():
                    return
                self.session = QMediaCaptureSession(self)
                self.sink = QVideoSink(self)
                self.session.setCamera(self.camera)
                self.session.setVideoSink(self.sink)
                # The producer callback stores one shared native frame only.
                # Conversion and encoding run when the owner's timer drains it.
                self.sink.videoFrameChanged.connect(self.receive, Qt.ConnectionType.DirectConnection)
                self.camera.errorOccurred.connect(self.error, Qt.ConnectionType.QueuedConnection)
                self.inventory = QMediaDevices(self)
                self.inventory.videoInputsChanged.connect(self.check_device, Qt.ConnectionType.QueuedConnection)
                self.camera.cameraDeviceChanged.connect(self.check_device, Qt.ConnectionType.QueuedConnection)
                self.check_device()
                if self.failed is not None:
                    return
                self.timer = QTimer(self)
                self.timer.setInterval(20)
                self.timer.timeout.connect(self.poll)
                self.timer.start()
                if not cancelled.is_set():
                    self.camera.start()

            @Slot(QVideoFrame)
            def receive(self, frame):
                try:
                    if cancelled.is_set() or self.retired or not frame.isValid():
                        return
                    image_dimensions(frame.width(), frame.height())
                    with self.lock:
                        if not cancelled.is_set() and not self.retired:
                            self.latest = (QVideoFrame(frame), clock())
                except Exception:
                    self.failed = CaptureError('capture_invalid_image')

            @Slot(QCamera.Error, str)
            def error(self, *_):
                self.failed = CaptureError('capture_device_failed')
                loop.quit()

            @Slot()
            def check_device(self):
                if cancelled.is_set() or self.retired or self.failed is not None:
                    return
                try:
                    if (len(selected_devices()) == 1
                            and bytes(self.camera.cameraDevice().id()) == backend.selection):
                        return
                except Exception:
                    pass
                self.failed = CaptureError('capture_device_unavailable')
                loop.quit()

            @Slot()
            def poll(self):
                if cancelled.is_set():
                    loop.quit()
                    return
                if self.failed is not None:
                    loop.quit()
                    return
                try:
                    if not self.received and time.monotonic() > self.first_frame_deadline:
                        raise CaptureError('capture_device_failed')
                    now = clock()
                    if now < self.next_frame:
                        return
                    with self.lock:
                        latest, self.latest = self.latest, None
                    if latest is None:
                        return
                    frame, captured = latest
                    image_dimensions(frame.width(), frame.height())
                    image = camera_image(frame)
                    if image.isNull():
                        raise CaptureError('capture_invalid_image')
                    if not cancelled.is_set():
                        publish(image, captured)
                        self.received = True
                    self.next_frame = now + interval_ms
                except Exception as error:
                    self.failed = error if isinstance(error, CaptureError) else CaptureError('capture_invalid_image')
                    loop.quit()

        owner = Owner()
        if not cancelled.is_set() and owner.failed is None:
            loop.exec()
        if owner.failed is not None:
            raise owner.failed

    def close(self):
        from PySide6.QtCore import QCoreApplication, QEvent, QEventLoop, QTimer
        import shiboken6

        owner = self.owner
        if owner is None:
            return True
        objects = [value for value in (owner.timer, owner.camera, owner.session, owner.sink,
                                       owner.inventory, owner)
                   if value is not None]
        if not shiboken6.isValid(owner):
            if all(not shiboken6.isValid(value) for value in objects):
                self.owner = None
                return True
            return False
        if owner.timer is not None and shiboken6.isValid(owner.timer):
            owner.timer.stop()
        with owner.lock:
            owner.retired = True
            owner.latest = None
        if owner.sink is not None and shiboken6.isValid(owner.sink):
            try:
                owner.sink.videoFrameChanged.disconnect(owner.receive)
            except (RuntimeError, TypeError):
                pass
        if owner.camera is not None and shiboken6.isValid(owner.camera):
            owner.camera.stop()
            if owner.camera.isActive():
                # A stopped property is required before native destruction.
                settling = QEventLoop()
                timer = QTimer()
                timer.setInterval(20)
                timer.timeout.connect(lambda: settling.quit() if not owner.camera.isActive() else None)
                timer.start()
                QTimer.singleShot(3000, settling.quit)
                settling.exec()
                timer.stop()
                if owner.camera.isActive():
                    return False
        if owner.session is not None and shiboken6.isValid(owner.session):
            owner.session.setCamera(None)
            owner.session.setVideoSink(None)
        owner.deleteLater()
        # Send only deferred deletion events on this owning thread. QObject
        # destruction completes before returning; intent alone is not close proof.
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        if all(not shiboken6.isValid(value) for value in objects):
            self.owner = None
            return True
        return False


def _backend(source, selection):
    return _ScreenBackend(selection) if source == 'screen' else _WebcamBackend(selection)


class NativeCaptureWorker:
    """One explicitly selected source, one native owner, one pending frame.

    Fixtures may replace the backend factory with ``(source, selection)``.
    Backends run ``run(cancelled, publish(raw, captured_at_ms), interval_ms,
    clock)`` and return only after sampling stops. ``close() is True`` proves
    actual cleanup. Failed cleanup retains the owner and its thread; a later
    close request retries on that same thread. No native join runs in close(0).
    """

    def __init__(self, source, session_id, generation, selection, *, interval_ms=1000,
                 jpeg_width=MAX_JPEG_WIDTH, jpeg_quality=DEFAULT_JPEG_QUALITY,
                 backend_factory=None, clock=lambda: time.monotonic() * 1000):
        if (type(source) is not str or source not in ('screen', 'webcam')
                or not valid_identity(session_id) or not valid_counter(generation)
                or not finite(interval_ms)
                or not 100 <= interval_ms <= 30000 or not callable(clock)
                or backend_factory is not None and not callable(backend_factory)):
            raise ValueError('Explicit bounded capture identity and interval are required')
        validate_jpeg_options(jpeg_width, jpeg_quality)
        self.selection = _selection(source, selection)
        self.source, self.session_id, self.generation = source, session_id, generation
        self.cancelled = threading.Event()
        self._retry_cleanup = threading.Event()
        self._lock = threading.Lock()
        self._frame = None
        self._result = None
        self._owner = None
        self._sequence = 0
        self._last_captured = None
        self.thread = threading.Thread(target=self._run,
            args=(backend_factory or _backend, interval_ms, clock, jpeg_width, jpeg_quality),
            name='amika-vision-capture', daemon=False)
        self.thread.start()

    @property
    def result(self):
        with self._lock:
            return self._result

    @property
    def stopped(self):
        return not self.thread.is_alive() and self._owner is None

    def drain(self):
        with self._lock:
            frame, self._frame = self._frame, None
            return () if frame is None or self.cancelled.is_set() else (frame,)

    def cancel(self):
        self.cancelled.set()
        with self._lock:
            self._frame = None

    def close(self, *, timeout=0):
        self.cancel()
        self._retry_cleanup.set()
        return self.wait(timeout) if timeout else self.stopped

    def wait(self, timeout=5):
        if threading.current_thread() is self.thread:
            raise RuntimeError('A native capture owner cannot join itself')
        self.thread.join(timeout)
        return self.stopped

    def _run(self, factory, interval_ms, clock, jpeg_width, jpeg_quality):
        outcome = (False, 'capture_cancelled')

        def publish(raw, captured):
            if self.cancelled.is_set():
                return
            now = clock()
            if (not finite(captured) or not finite(now)
                    or not 0 <= captured <= now <= 1e15
                    or self._last_captured is not None and captured < self._last_captured):
                raise CaptureError('capture_clock_invalid')
            try:
                image, signature = encode_image(raw, self.source, max_width=jpeg_width, quality=jpeg_quality)
                self._sequence += 1
                frame = CaptureFrame(self.source, self.session_id, self.generation,
                                     self._sequence, captured, image, signature)
            except (ValueError, TypeError, OverflowError):
                raise CaptureError('capture_invalid_image') from None
            self._last_captured = captured
            with self._lock:
                if not self.cancelled.is_set():
                    self._frame = frame

        try:
            if not self.cancelled.is_set():
                self._owner = factory(self.source, self.selection)
                if not self.cancelled.is_set():
                    self._owner.run(self.cancelled, publish, interval_ms, clock)
                    outcome = (False, 'capture_cancelled') if self.cancelled.is_set() else (True, 'capture_complete')
        except CaptureError as error:
            outcome = (False, error.code)
            with self._lock:
                self._frame = None
        except Exception:
            outcome = (False, 'capture_failed')
        finally:
            while self._owner is not None:
                try:
                    closed = self._owner.close() is True
                except Exception:
                    closed = False
                if closed:
                    self._owner = None
                    break
                with self._lock:
                    self._result = (False, 'capture_cleanup_failed')
                    self._frame = None
                self._retry_cleanup.wait()
                self._retry_cleanup.clear()
            with self._lock:
                if self._result is None:
                    self._result = outcome
                if self.cancelled.is_set() or not self._result[0]:
                    self._frame = None
