"""Device-free GDI crop, native-close and window-affinity admission contracts."""

import ctypes
from dataclasses import FrozenInstanceError
import os
from types import SimpleNamespace
from threading import Thread

import pytest

from amika.desktop import capture


class FakeApi:
    def __init__(self, *failures, owner=None):
        self.failures = set(failures)
        self.calls = []
        self.owner = os.getpid() if owner is None else owner
        self.affinity = 0
        self.buffer = None

    def GetSystemMetrics(self, index):
        return {76: -500, 77: -200, 78: 3000, 79: 1200}[index]

    def GetDC(self, hwnd):
        self.calls.append(("screen", hwnd))
        return 0 if "screen" in self.failures else 10

    def CreateCompatibleDC(self, screen):
        self.calls.append(("memory", screen))
        return 0 if "memory" in self.failures else 20

    def CreateDIBSection(self, screen, info, colors, bits, section, offset):
        header = info._obj.header
        self.calls.append(("bitmap", screen, header.width, header.height,
                           header.planes, header.bit_count, header.size_image,
                           colors, section, offset))
        if "bitmap" in self.failures:
            return 0
        self.buffer = ctypes.create_string_buffer(b"\x11\x49\x83\x00" *
                                                 (header.width * -header.height))
        if "bitmap_pointer" not in self.failures:
            bits._obj.value = ctypes.addressof(self.buffer)
        return 30

    def SelectObject(self, memory, bitmap):
        self.calls.append(("select", memory, bitmap))
        if bitmap == 30:
            return capture._INVALID_HANDLE if "select" in self.failures else 40
        return 0 if "restore" in self.failures else 30

    def BitBlt(self, memory, x, y, width, height, screen, left, top, operation):
        self.calls.append(("capture", memory, x, y, width, height, screen,
                           left, top, operation))
        if "native_exception" in self.failures:
            raise OSError("fixture native failure")
        return "capture" not in self.failures

    def GdiFlush(self):
        self.calls.append(("flush",))
        return "flush" not in self.failures

    def DeleteDC(self, memory):
        self.calls.append(("delete_dc", memory))
        return "delete_dc" not in self.failures

    def DeleteObject(self, bitmap):
        self.calls.append(("delete_bitmap", bitmap))
        return "delete_bitmap" not in self.failures

    def ReleaseDC(self, hwnd, screen):
        self.calls.append(("release_screen", hwnd, screen))
        return "release_screen" not in self.failures

    def GetWindowThreadProcessId(self, hwnd, owner):
        self.calls.append(("owner", hwnd))
        owner._obj.value = self.owner
        return 0 if "owner" in self.failures else 11

    def GetClientRect(self, hwnd, rect):
        self.calls.append(("client", hwnd))
        rect._obj.left, rect._obj.top = 2, 3
        rect._obj.right, rect._obj.bottom = 642, 483
        return "client" not in self.failures

    def ClientToScreen(self, hwnd, point):
        self.calls.append(("map", hwnd, point._obj.x, point._obj.y))
        point._obj.x += 500
        point._obj.y += 120
        return "map" not in self.failures

    def SetWindowDisplayAffinity(self, hwnd, value):
        self.calls.append(("set_affinity", hwnd, value))
        if "set_affinity" in self.failures:
            return False
        self.affinity = value
        return True

    def GetWindowDisplayAffinity(self, hwnd, value):
        self.calls.append(("read_affinity", hwnd))
        value._obj.value = 1 if "affinity_mismatch" in self.failures else self.affinity
        return "read_affinity" not in self.failures

    @staticmethod
    def last_error():
        return 123


@pytest.fixture(autouse=True)
def release_fixture_handles():
    assert capture.retry_capture_cleanup()
    yield
    for api, _ in capture._pending_cleanup:
        api.failures.clear()
    assert capture.retry_capture_cleanup()


def test_exact_bounded_crop_is_top_down_immutable_and_closed_before_return():
    api = FakeApi()
    result = capture.capture_crop((-80, -30, 2, 3), api=api)
    assert result.bounds == (-80, -30, 2, 3)
    assert result.width == 2 and result.height == 3
    assert result.bgra == b"\x11\x49\x83\x00" * 6
    assert type(result.bgra) is bytes
    assert result.backend == "gdi-bitblt-captureblt"
    assert ("bitmap", 10, 2, -3, 1, 32, 24, 0, None, 0) in api.calls
    assert ("capture", 20, 0, 0, 2, 3, 10, -80, -30,
            0x00CC0020 | 0x40000000) in api.calls
    assert api.calls[-4:] == [("select", 20, 40), ("delete_dc", 20),
                             ("delete_bitmap", 30), ("release_screen", None, 10)]
    with pytest.raises(FrozenInstanceError):
        result.width = 9


@pytest.mark.parametrize("bounds", [
    None, "1,2,3,4", (0, 0, 1), (True, 0, 2, 3), (0, 0, 1.0, 2),
    (0, 0, 0, 1), (0, 0, 1, -1), (0, 0, 4097, 1), (0, 0, 4096, 4096),
    ((1 << 31) - 1, 0, 1, 1), (-(1 << 31) - 1, 0, 1, 1),
])
def test_invalid_crop_never_opens_native_handles(bounds):
    api = FakeApi()
    with pytest.raises(ValueError):
        capture.capture_crop(bounds, api=api)
    assert api.calls == []


@pytest.mark.parametrize("bounds", [(-501, 0, 1, 1), (0, -201, 1, 1),
                                    (2499, 0, 2, 1), (0, 999, 1, 2)])
def test_off_desktop_crop_fails_before_getdc(bounds):
    api = FakeApi()
    with pytest.raises(capture.CaptureError, match="crop_outside_desktop"):
        capture.capture_crop(bounds, api=api)
    assert api.calls == []


@pytest.mark.parametrize("failure,code,releases", [
    ("screen", "screen_dc_failed", []),
    ("memory", "memory_dc_failed", [("release_screen", None, 10)]),
    ("bitmap", "bitmap_failed", [("delete_dc", 20), ("release_screen", None, 10)]),
    ("bitmap_pointer", "bitmap_failed", [("delete_dc", 20), ("delete_bitmap", 30),
                                       ("release_screen", None, 10)]),
    ("select", "select_bitmap_failed", [("delete_dc", 20), ("delete_bitmap", 30),
                                       ("release_screen", None, 10)]),
    ("capture", "capture_failed", [("select", 20, 40), ("delete_dc", 20),
                                    ("delete_bitmap", 30), ("release_screen", None, 10)]),
    ("flush", "capture_flush_failed", [("select", 20, 40), ("delete_dc", 20),
                                       ("delete_bitmap", 30), ("release_screen", None, 10)]),
    ("native_exception", "capture_failed", [("select", 20, 40), ("delete_dc", 20),
                                             ("delete_bitmap", 30),
                                             ("release_screen", None, 10)]),
])
def test_each_native_failure_releases_all_acquired_resources(failure, code, releases):
    api = FakeApi(failure)
    with pytest.raises(capture.CaptureError, match=code):
        capture.capture_crop((0, 0, 2, 3), api=api)
    if releases:
        assert api.calls[-len(releases):] == releases
    else:
        assert api.calls == [("screen", None)]
    assert capture.retry_capture_cleanup()


@pytest.mark.parametrize("failure", ["delete_dc", "delete_bitmap", "release_screen"])
def test_failed_native_close_withholds_pixels_and_blocks_capture_until_explicit_retry(failure):
    api = FakeApi(failure)
    with pytest.raises(capture.CaptureError) as caught:
        capture.capture_crop((0, 0, 2, 3), api=api)
    assert caught.value.code == "capture_cleanup_failed"
    assert caught.value.cleanup_errors == (f"{failure}_failed",)
    assert ("delete_dc", 20) in api.calls
    assert ("delete_bitmap", 30) in api.calls
    assert ("release_screen", None, 10) in api.calls
    other = FakeApi()
    with pytest.raises(capture.CaptureError, match="capture_cleanup_pending"):
        capture.capture_crop((0, 0, 2, 3), api=other)
    assert not capture.retry_capture_cleanup()
    assert other.calls == []
    api.failures.clear()
    assert capture.retry_capture_cleanup()
    assert capture.capture_crop((0, 0, 2, 3), api=other).width == 2


def test_failed_restore_still_destroys_dc_before_bitmap_and_reports_close_anomaly():
    api = FakeApi("restore")
    with pytest.raises(capture.CaptureError) as caught:
        capture.capture_crop((0, 0, 2, 3), api=api)
    assert caught.value.cleanup_errors == ("restore_bitmap_failed",)
    assert api.calls[-3:] == [("delete_dc", 20), ("delete_bitmap", 30),
                             ("release_screen", None, 10)]
    assert capture.retry_capture_cleanup()


def test_cleanup_failure_takes_precedence_over_capture_failure():
    api = FakeApi("capture", "delete_dc")
    with pytest.raises(capture.CaptureError, match="capture_cleanup_failed"):
        capture.capture_crop((0, 0, 2, 3), api=api)


def test_retained_dc_cleanup_cannot_move_to_a_different_thread():
    api = FakeApi("release_screen")
    with pytest.raises(capture.CaptureError, match="capture_cleanup_failed"):
        capture.capture_crop((0, 0, 2, 3), api=api)
    api.failures.clear()
    before = list(api.calls)
    results = []
    thread = Thread(target=lambda: results.append(capture.retry_capture_cleanup()))
    thread.start()
    thread.join(timeout=1)
    assert not thread.is_alive() and results == [False]
    assert api.calls == before
    assert capture.retry_capture_cleanup()


def test_concurrent_capture_and_cleanup_retry_do_not_enter_native_api():
    api = FakeApi()
    capture._capture_lock.acquire()
    try:
        with pytest.raises(capture.CaptureError, match="capture_busy"):
            capture.capture_crop((0, 0, 2, 3), api=api)
        assert not capture.retry_capture_cleanup()
        assert api.calls == []
    finally:
        capture._capture_lock.release()


@pytest.mark.parametrize("enabled,expected", [(True, 0x11), (False, 0)])
def test_owned_window_affinity_set_and_readback_never_claim_physical_capture(enabled, expected):
    api = FakeApi()
    result = capture.set_capture_exclusion(100, enabled, api=api)
    assert result.applied and result.owner_verified and result.reason == "applied"
    assert result.affinity == expected and result.requested is enabled
    assert result.physical_capture_verified is False
    assert api.calls == [("owner", 100), ("set_affinity", 100, expected),
                         ("read_affinity", 100)]


def test_affinity_can_check_explicit_owned_child_identity():
    api = FakeApi(owner=12345)
    assert capture.set_capture_exclusion(100, owner_pid=12345, api=api).applied
    wrong = FakeApi(owner=12345)
    result = capture.set_capture_exclusion(100, owner_pid=12346, api=wrong)
    assert not result.applied and not result.owner_verified
    assert wrong.calls == [("owner", 100)]


@pytest.mark.parametrize("failure,reason", [
    ("owner", "window_owner_mismatch"), ("set_affinity", "set_affinity_failed"),
    ("read_affinity", "read_affinity_failed"), ("affinity_mismatch", "affinity_mismatch"),
])
def test_affinity_failure_never_reports_applied(failure, reason):
    result = capture.set_capture_exclusion(100, api=FakeApi(failure))
    assert not result.applied and result.reason == reason
    assert not result.physical_capture_verified


@pytest.mark.parametrize("hwnd,enabled,pid", [(0, True, None), (True, True, None),
                                            (100, 1, None), (100, True, 0),
                                            (100, True, True), (100, True, 1 << 32)])
def test_invalid_affinity_inputs_never_touch_native_window(hwnd, enabled, pid):
    api = FakeApi()
    with pytest.raises(ValueError):
        capture.set_capture_exclusion(hwnd, enabled, owner_pid=pid, api=api)
    assert api.calls == []


def test_client_bounds_maps_both_native_corners_without_qt_scale_assumptions():
    api = FakeApi()
    assert capture.client_bounds(100, api=api) == (502, 123, 640, 480)
    assert api.calls == [("owner", 100), ("client", 100),
                         ("map", 100, 2, 3), ("map", 100, 642, 483)]


@pytest.mark.parametrize("failure,code", [("owner", "window_owner_mismatch"),
                                         ("client", "client_bounds_failed"),
                                         ("map", "client_bounds_failed")])
def test_client_bounds_failure_is_visible_and_opens_no_capture(failure, code):
    api = FakeApi(failure)
    with pytest.raises(capture.CaptureError, match=code):
        capture.client_bounds(100, api=api)
    assert not any(call[0] == "screen" for call in api.calls)


def test_client_bounds_rejects_unrelated_window():
    api = FakeApi(owner=os.getpid() + 1)
    with pytest.raises(capture.CaptureError, match="window_owner_mismatch"):
        capture.client_bounds(100, api=api)
    assert api.calls == [("owner", 100)]


def test_non_windows_native_api_is_unavailable_without_loading_dlls(monkeypatch):
    monkeypatch.setattr(capture, "os", SimpleNamespace(name="posix", getpid=os.getpid))
    with pytest.raises(capture.CaptureError, match="windows_required"):
        capture.capture_crop((0, 0, 2, 3))
    result = capture.set_capture_exclusion(100)
    assert not result.applied and result.reason == "windows_required"
