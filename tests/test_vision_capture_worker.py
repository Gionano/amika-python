"""Owned visual worker race/device fixtures; no physical screen/camera capture."""

import threading
import time
from types import SimpleNamespace

from PySide6.QtGui import QColor, QImage
import pytest

from amika.desktop.capture import DesktopCrop
from amika.vision.capture_worker import CaptureError, NativeCaptureWorker, _ScreenBackend
from amika.vision.image import camera_image


_APP = None


def image():
    result = QImage(3, 2, QImage.Format.Format_RGB888)
    result.fill(QColor(100, 120, 140))
    return result


def test_nv12_camera_conversion_respects_plane_stride_and_unmaps():
    from PySide6.QtCore import QSize
    from PySide6.QtMultimedia import QVideoFrame, QVideoFrameFormat

    surface = QVideoFrameFormat(QSize(14, 12), QVideoFrameFormat.PixelFormat.Format_NV12)
    surface.setColorRange(QVideoFrameFormat.ColorRange.ColorRange_Video)
    surface.setColorSpace(QVideoFrameFormat.ColorSpace.ColorSpace_BT709)
    frame = QVideoFrame(surface)
    assert frame.map(QVideoFrame.MapMode.WriteOnly)
    for index, rows in enumerate((12, 6)):
        bits = frame.bits(index)
        stride = frame.bytesPerLine(index)
        bits[:] = b'\xff' * len(bits)
        for row in range(rows):
            start = row * stride
            bits[start:start + 14] = b'\x80' * 14
    frame.unmap()
    converted = camera_image(frame)
    assert converted.size() == QSize(14, 12)
    assert all(125 <= value <= 135 for value in converted.pixelColor(13, 11).getRgb()[:3])
    assert not frame.isMapped()


def until(predicate, timeout=3):
    deadline = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() >= deadline:
            raise AssertionError('Fixture did not reach its required ownership state')
        time.sleep(.005)


class FixtureBackend:
    def __init__(self, count=1, *, blocking=True, close_allowed=True, error=None):
        self.count, self.blocking, self.close_allowed, self.error = count, blocking, close_allowed, error
        self.started = threading.Event()
        self.published = threading.Event()
        self.close_attempted = threading.Event()
        self.release = threading.Event()
        self.threads = []
        self.closed = False

    def run(self, cancelled, publish, interval_ms, clock):
        self.threads.append(threading.current_thread())
        self.started.set()
        if self.error:
            raise self.error
        for _ in range(self.count):
            publish(image(), clock())
        self.published.set()
        if self.blocking:
            self.release.wait(3)

    def close(self):
        self.threads.append(threading.current_thread())
        self.close_attempted.set()
        self.closed = self.close_allowed
        return self.closed


def worker(backend, **options):
    return NativeCaptureWorker('screen', 'capture-a', 1, (0, 0, 3, 2),
        backend_factory=lambda source, selection: backend, **options)


def test_native_work_and_encoding_are_off_gui_with_newest_only_delivery(monkeypatch):
    import amika.vision.capture_worker as module
    original = module.encode_image
    encode_threads = []

    def encode(*args, **kwargs):
        encode_threads.append(threading.current_thread())
        return original(*args, **kwargs)

    monkeypatch.setattr(module, 'encode_image', encode)
    backend = FixtureBackend(30)
    capture = worker(backend, jpeg_width=640, jpeg_quality=55)
    try:
        assert backend.published.wait(3)
        frames = capture.drain()
        assert len(frames) == 1 and frames[0].sequence == 30
        assert frames[0].source == 'screen' and frames[0].session_id == 'capture-a'
        assert frames[0].generation == 1 and frames[0].image[:2] == b'\xff\xd8'
        assert frames[0].image == original(image(), 'screen', max_width=640, quality=55)[0]
        assert capture.drain() == ()
        assert set(encode_threads) == {capture.thread}
        assert capture.thread is not threading.current_thread()
        assert capture.result is None and not capture.stopped
    finally:
        capture.cancel()
        backend.release.set()
        assert capture.close(timeout=3)
    assert backend.closed and set(backend.threads) == {capture.thread}
    assert capture.result == (False, 'capture_cancelled')


def test_cancel_and_close_zero_do_not_join_or_drop_a_blocked_native_owner():
    backend = FixtureBackend()
    capture = worker(backend)
    try:
        assert backend.published.wait(3)
        started = time.monotonic()
        assert not capture.close(timeout=0)
        assert time.monotonic() - started < .2
        assert capture.cancelled.is_set() and capture.drain() == ()
        assert not capture.stopped and capture.result is None
    finally:
        backend.release.set()
        assert capture.close(timeout=3)


def test_cancel_during_factory_startup_prevents_sampling_and_closes_that_owner():
    entered, resume = threading.Event(), threading.Event()
    backend = FixtureBackend(blocking=False)

    def factory(source, selection):
        entered.set()
        assert resume.wait(3)
        return backend

    capture = NativeCaptureWorker('webcam', 'camera-a', 2, b'fixture-id', backend_factory=factory)
    try:
        assert entered.wait(3)
        capture.cancel()
    finally:
        resume.set()
        assert capture.close(timeout=3)
    assert not backend.started.is_set() and backend.closed
    assert capture.drain() == () and capture.result == (False, 'capture_cancelled')


def test_cleanup_failure_retains_owner_until_same_thread_retry_succeeds():
    backend = FixtureBackend(blocking=False, close_allowed=False)
    capture = worker(backend)
    try:
        until(lambda: capture.result is not None)
        assert capture.result == (False, 'capture_cleanup_failed')
        assert not capture.stopped and capture.drain() == ()
        assert capture._owner is backend and capture.thread.is_alive()
        backend.close_allowed = True
        capture.close(timeout=0)
        assert capture.wait(3)
        assert capture._owner is None and backend.closed
        assert set(backend.threads) == {capture.thread}
        # The original release failure remains evidence after recovery.
        assert capture.result == (False, 'capture_cleanup_failed')
    finally:
        backend.close_allowed = True
        assert capture.close(timeout=3)


@pytest.mark.parametrize('error,code', [(CaptureError('capture_device_failed'), 'capture_device_failed'),
    (RuntimeError('secret fixture native exception'), 'capture_failed')])
def test_device_failure_closes_the_actual_owner_and_reports_only_a_fixed_code(error, code):
    backend = FixtureBackend(error=error)
    capture = worker(backend)
    assert capture.wait(3)
    assert capture.result == (False, code) and capture.drain() == () and backend.closed


def test_natural_finish_publishes_only_after_actual_owner_cleanup():
    backend = FixtureBackend(blocking=False)
    capture = worker(backend)
    assert capture.wait(3)
    assert capture.result == (True, 'capture_complete') and backend.closed
    assert capture.drain()[0].sequence == 1


@pytest.mark.parametrize('times', [(200, 100), (100, 99), (float('nan'), 100),
    (float('inf'), 100), (-1, 100), (10 ** 999, 100)])
def test_invalid_capture_times_are_not_retimestamped_as_fresh(times):
    class Backend(FixtureBackend):
        def run(self, cancelled, publish, interval_ms, clock):
            publish(image(), times[0])

    backend = Backend()
    capture = worker(backend, clock=lambda: times[1])
    assert capture.wait(3)
    assert capture.result == (False, 'capture_clock_invalid') and capture.drain() == ()


def test_timestamp_rewind_after_valid_frame_discards_the_queue():
    class Backend(FixtureBackend):
        def run(self, cancelled, publish, interval_ms, clock):
            publish(image(), 100)
            publish(image(), 99)

    backend = Backend()
    capture = worker(backend, clock=lambda: 200)
    assert capture.wait(3)
    assert capture.result == (False, 'capture_clock_invalid') and capture.drain() == ()


def test_invalid_raw_image_cannot_leave_a_previous_admitted_frame():
    class Backend(FixtureBackend):
        def run(self, cancelled, publish, interval_ms, clock):
            publish(image(), 100)
            publish(b'not-native-pixels', 101)

    capture = worker(Backend(), clock=lambda: 200)
    assert capture.wait(3)
    assert capture.result == (False, 'capture_invalid_image') and capture.drain() == ()


def test_screen_backend_uses_selected_bounds_and_retries_gdi_cleanup_on_owner(monkeypatch):
    import amika.desktop.capture as desktop
    calls, native_owner = [], []
    release_allowed = threading.Event()

    def crop(bounds):
        calls.append(('crop', bounds, threading.current_thread()))
        native_owner.append(threading.current_thread())
        raise desktop.CaptureError('capture_cleanup_failed')

    def cleanup():
        calls.append(('cleanup', threading.current_thread()))
        assert threading.current_thread() is native_owner[0]
        return release_allowed.is_set()

    monkeypatch.setattr(desktop, 'capture_crop', crop)
    monkeypatch.setattr(desktop, 'retry_capture_cleanup', cleanup)
    capture = worker(_ScreenBackend((-40, -20, 3, 2)))
    try:
        until(lambda: capture.result is not None)
        assert capture.result == (False, 'capture_cleanup_failed') and not capture.stopped
        assert calls[0] == ('crop', (-40, -20, 3, 2), capture.thread)
        release_allowed.set()
        assert capture.close(timeout=3)
        assert calls[-1] == ('cleanup', capture.thread)
    finally:
        release_allowed.set()
        assert capture.close(timeout=3)


def test_screen_backend_cancel_during_crop_discards_result_and_closes(monkeypatch):
    import amika.desktop.capture as desktop
    entered, release = threading.Event(), threading.Event()

    def crop(bounds):
        entered.set()
        assert release.wait(3)
        return DesktopCrop(bounds, 3, 2, b'\0' * 24)

    monkeypatch.setattr(desktop, 'capture_crop', crop)
    monkeypatch.setattr(desktop, 'retry_capture_cleanup', lambda: True)
    capture = worker(_ScreenBackend((0, 0, 3, 2)))
    try:
        assert entered.wait(3)
        capture.cancel()
    finally:
        release.set()
        assert capture.close(timeout=3)
    assert capture.drain() == () and capture.result == (False, 'capture_cancelled')


@pytest.mark.parametrize('source,selection', [('other', (0, 0, 2, 2)), ('screen', None),
    ('screen', (0, 0, True, 2)), ('screen', (0, 0, 4096, 4096)),
    ('webcam', None), ('webcam', b''), ('webcam', 'not-hex'), ('webcam', '0'),
    ('webcam', b'x' * 513)])
def test_invalid_source_selection_never_constructs_a_native_owner(source, selection):
    calls = []
    with pytest.raises(ValueError):
        NativeCaptureWorker(source, 'valid', 1, selection, backend_factory=lambda *_: calls.append(1))
    assert calls == []


@pytest.mark.parametrize('identity,generation,interval', [(' padded ', 1, 1000),
    ('a\nb', 1, 1000), ('x', True, 1000), ('x', -1, 1000),
    ('x', 1, 0), ('x', 1, True), ('x', 1, float('nan')), ('x', 1, 10 ** 999)])
def test_invalid_capture_identity_and_timing_are_rejected(identity, generation, interval):
    with pytest.raises(ValueError):
        NativeCaptureWorker('screen', identity, generation, (0, 0, 2, 2), interval_ms=interval)


@pytest.fixture
def camera_fixture(monkeypatch):
    """Use real Qt object/thread lifetimes with synthetic devices and frames."""
    from PySide6.QtCore import QObject, QTimer, Signal, QSize
    import PySide6.QtMultimedia as media
    from PySide6.QtWidgets import QApplication

    global _APP
    if QApplication.instance() is None:
        monkeypatch.setenv('QT_QPA_PLATFORM', 'offscreen')
        _APP = QApplication([])
    state = SimpleNamespace(calls=[], cameras=[], inventories=[], device_reads=0, delivered=threading.Event(),
        devices=[b'fixture-id'], formats=[(640, 480)], error=False, oversized=False, frames=20,
        enumeration_started=threading.Event(), enumeration_hold=None, format_failed=False)
    original_camera = media.QCamera

    class Format:
        def __init__(self, size):
            self.size = size

        def resolution(self):
            return QSize(*self.size)

    class Device:
        def __init__(self, identifier):
            self.identifier = identifier

        def id(self):
            return self.identifier

        def videoFormats(self):
            return [Format(size) for size in state.formats]

    class Camera(QObject):
        Error = original_camera.Error
        errorOccurred = Signal(original_camera.Error, str)
        cameraDeviceChanged = Signal()

        def __init__(self, device, parent):
            super().__init__(parent)
            state.calls.append(('construct', threading.current_thread(), device.identifier))
            state.cameras.append(self)
            self.active = False
            self.session = None
            self.device = device
            self.destroyed.connect(lambda *_: state.calls.append(('destroy', threading.current_thread())))

        def setCameraFormat(self, value):
            state.calls.append(('format', threading.current_thread(), value.size))
            if state.format_failed:
                raise RuntimeError('fixture native format failure')

        def cameraDevice(self):
            state.device_reads += 1
            return self.device

        def start(self):
            state.calls.append(('start', threading.current_thread()))
            self.active = True
            QTimer.singleShot(0, self.deliver)

        def deliver(self):
            if state.error:
                self.errorOccurred.emit(original_camera.Error.CameraError, 'fixture private native detail')
            else:
                raw = QImage(4097, 1, QImage.Format.Format_RGB888) if state.oversized else image()
                for _ in range(state.frames):
                    self.session.sink.videoFrameChanged.emit(media.QVideoFrame(raw))
            state.delivered.set()

        def stop(self):
            state.calls.append(('stop', threading.current_thread()))
            self.active = False

        def isActive(self):
            return self.active

    class Session(QObject):
        def __init__(self, parent):
            super().__init__(parent)
            self.camera = self.sink = None

        def setCamera(self, value):
            if self.camera is not None:
                self.camera.session = None
            self.camera = value
            if value is not None:
                value.session = self

        def setVideoSink(self, value):
            self.sink = value

    class Sink(QObject):
        videoFrameChanged = Signal(media.QVideoFrame)

    class MediaDevices(QObject):
        videoInputsChanged = Signal()

        def __init__(self, parent):
            super().__init__(parent)
            state.inventories.append(self)

        @staticmethod
        def videoInputs():
            state.enumeration_started.set()
            if state.enumeration_hold is not None:
                assert state.enumeration_hold.wait(3)
            return [Device(value) for value in state.devices]

    monkeypatch.setattr(media, 'QMediaDevices', MediaDevices)
    monkeypatch.setattr(media, 'QCamera', Camera)
    monkeypatch.setattr(media, 'QMediaCaptureSession', Session)
    monkeypatch.setattr(media, 'QVideoSink', Sink)
    return state


def test_webcam_qt_owner_uses_exact_device_and_destroys_native_objects_before_stopped(camera_fixture):
    import shiboken6
    state = camera_fixture
    capture = NativeCaptureWorker('webcam', 'camera-a', 1, b'fixture-id', clock=lambda: 100)
    frames = []
    try:
        assert state.delivered.wait(3)

        def admitted():
            frames.extend(capture.drain())
            return bool(frames)

        until(admitted)
        assert frames[0].source == 'webcam' and frames[0].signature.width == 64
        assert frames[0].sequence == 1 and frames[0].captured_at_ms == 100
        assert capture.drain() == ()
        assert not capture.stopped and capture.result is None
    finally:
        assert capture.close(timeout=3)
    assert capture.result == (False, 'capture_cancelled')
    assert not shiboken6.isValid(state.cameras[0])
    assert not shiboken6.isValid(state.inventories[0])
    assert state.calls[0] == ('construct', capture.thread, b'fixture-id')
    assert all(value[1] is capture.thread for value in state.calls)
    assert any(value[0] == 'stop' for value in state.calls)
    assert state.calls[-1] == ('destroy', capture.thread)


@pytest.mark.parametrize('devices', [[], [b'other-id'], [b'fixture-id', b'fixture-id']])
def test_webcam_never_substitutes_default_or_ambiguous_device(camera_fixture, devices):
    camera_fixture.devices = devices
    capture = NativeCaptureWorker('webcam', 'camera-a', 1, b'fixture-id')
    assert capture.wait(3)
    assert capture.result == (False, 'capture_device_unavailable')
    assert camera_fixture.cameras == [] and capture.drain() == ()


@pytest.mark.parametrize('formats', [[], [(4097, 1)], [(4096, 4096)], [(0, 480)]])
def test_camera_format_budget_is_checked_before_constructing_device(camera_fixture, formats):
    camera_fixture.formats = formats
    capture = NativeCaptureWorker('webcam', 'camera-a', 1, b'fixture-id')
    assert capture.wait(3)
    assert capture.result == (False, 'capture_device_unavailable')
    assert camera_fixture.cameras == []


def test_webcam_selects_bounded_format_instead_of_oversized_native_default(camera_fixture):
    state = camera_fixture
    state.formats = [(4096, 4096), (1920, 1080), (1280, 720), (640, 480)]
    capture = NativeCaptureWorker('webcam', 'camera-a', 1, b'fixture-id', clock=lambda: 100)
    try:
        assert state.delivered.wait(3)
        assert ('format', capture.thread, (1280, 720)) in state.calls
    finally:
        assert capture.close(timeout=3)


def test_camera_error_drops_frames_and_closes_qt_owner_with_safe_code(camera_fixture):
    camera_fixture.error = True
    capture = NativeCaptureWorker('webcam', 'camera-a', 1, b'fixture-id')
    assert capture.wait(3)
    assert capture.result == (False, 'capture_device_failed') and capture.drain() == ()
    assert camera_fixture.calls[-1] == ('destroy', capture.thread)


def test_camera_removal_ignores_unrelated_arrivals_and_requires_a_new_capture(camera_fixture):
    state = camera_fixture
    capture = NativeCaptureWorker('webcam', 'camera-a', 1, b'fixture-id')
    try:
        assert state.delivered.wait(3)
        count = state.device_reads
        state.devices = [b'fixture-id', b'other-id']
        state.inventories[-1].videoInputsChanged.emit()
        until(lambda: state.device_reads > count)
        assert not capture.stopped and capture.result is None
        state.devices = [b'other-id']
        state.inventories[-1].videoInputsChanged.emit()
        assert capture.wait(3)
        assert capture.result == (False, 'capture_device_unavailable')
        assert capture.drain() == ()
        assert len(state.cameras) == 1
    finally:
        assert capture.close(timeout=3)

    state.devices = [b'fixture-id', b'other-id']
    state.delivered.clear()
    reopened = NativeCaptureWorker('webcam', 'camera-b', 2, b'fixture-id')
    try:
        assert state.delivered.wait(3)
        assert len(state.cameras) == 2
        assert state.cameras[-1].cameraDevice().id() == b'fixture-id'
    finally:
        assert reopened.close(timeout=3)


def test_webcam_retires_if_qt_changes_the_active_device(camera_fixture):
    state = camera_fixture
    state.devices.append(b'other-id')
    capture = NativeCaptureWorker('webcam', 'camera-a', 1, b'fixture-id')
    try:
        assert state.delivered.wait(3)
        camera = state.cameras[0]
        camera.device = type(camera.device)(b'other-id')
        camera.cameraDeviceChanged.emit()
        assert capture.wait(3)
        assert capture.result == (False, 'capture_device_unavailable')
        assert capture.drain() == ()
    finally:
        assert capture.close(timeout=3)


def test_oversized_real_video_frame_is_rejected_before_conversion(camera_fixture):
    camera_fixture.oversized = True
    capture = NativeCaptureWorker('webcam', 'camera-a', 1, b'fixture-id')
    assert capture.wait(3)
    assert capture.result == (False, 'capture_invalid_image') and capture.drain() == ()
    assert camera_fixture.calls[-1] == ('destroy', capture.thread)


def test_cancelled_device_enumeration_never_constructs_or_starts_camera(camera_fixture):
    state = camera_fixture
    state.enumeration_hold = threading.Event()
    capture = NativeCaptureWorker('webcam', 'camera-a', 1, b'fixture-id')
    try:
        assert state.enumeration_started.wait(3)
        capture.cancel()
    finally:
        state.enumeration_hold.set()
        assert capture.close(timeout=3)
    assert state.cameras == [] and capture.drain() == ()
    assert capture.result == (False, 'capture_cancelled')


def test_partial_qt_camera_start_failure_destroys_native_owner(camera_fixture):
    camera_fixture.format_failed = True
    capture = NativeCaptureWorker('webcam', 'camera-a', 1, b'fixture-id')
    assert capture.wait(3)
    assert capture.result == (False, 'capture_failed') and capture.drain() == ()
    assert camera_fixture.calls[-1] == ('destroy', capture.thread)
