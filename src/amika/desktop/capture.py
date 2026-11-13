"""Bounded GDI diagnostic crops and owned-window capture affinity.

The crop function is synchronous native I/O. Run it in a bounded owned worker,
never on an interactive GUI slot. GDI BitBlt evidence applies to that backend;
it does not establish Windows Graphics Capture, OBS, or other capture behavior.
"""

import ctypes
from ctypes import wintypes
from dataclasses import dataclass
import os
import threading


BACKEND = "gdi-bitblt-captureblt"
MAX_DIMENSION = 4096
MAX_PIXELS = 4 * 1024 * 1024
WDA_NONE = 0
WDA_EXCLUDEFROMCAPTURE = 0x11
_INVALID_HANDLE = ctypes.c_void_p(-1).value
_capture_lock = threading.Lock()
_pending_cleanup = []


class CaptureError(RuntimeError):
    def __init__(self, code, *, cleanup_errors=()):
        self.code = code
        self.cleanup_errors = tuple(cleanup_errors)
        super().__init__(code)


@dataclass(frozen=True)
class DesktopCrop:
    bounds: tuple[int, int, int, int]
    width: int
    height: int
    bgra: bytes
    backend: str = BACKEND


@dataclass(frozen=True)
class AffinityResult:
    requested: bool
    applied: bool
    affinity: int | None
    winerror: int
    owner_verified: bool
    reason: str
    physical_capture_verified: bool = False


class _BitmapHeader(ctypes.Structure):
    _fields_ = [
        ("size", wintypes.DWORD), ("width", wintypes.LONG),
        ("height", wintypes.LONG), ("planes", wintypes.WORD),
        ("bit_count", wintypes.WORD), ("compression", wintypes.DWORD),
        ("size_image", wintypes.DWORD), ("x_pels", wintypes.LONG),
        ("y_pels", wintypes.LONG), ("colors_used", wintypes.DWORD),
        ("colors_important", wintypes.DWORD),
    ]


class _BitmapInfo(ctypes.Structure):
    _fields_ = [("header", _BitmapHeader), ("color", wintypes.DWORD)]


class _NativeApi:
    def __init__(self):
        if os.name != "nt":
            raise CaptureError("windows_required")
        self.user32 = ctypes.WinDLL("user32", use_last_error=True)
        self.gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
        signatures = (
            (self.user32, "GetDC", [wintypes.HWND], wintypes.HDC),
            (self.user32, "ReleaseDC", [wintypes.HWND, wintypes.HDC], ctypes.c_int),
            (self.user32, "GetSystemMetrics", [ctypes.c_int], ctypes.c_int),
            (self.user32, "GetWindowThreadProcessId",
             [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)], wintypes.DWORD),
            (self.user32, "GetClientRect", [wintypes.HWND, ctypes.POINTER(wintypes.RECT)],
             wintypes.BOOL),
            (self.user32, "ClientToScreen", [wintypes.HWND, ctypes.POINTER(wintypes.POINT)],
             wintypes.BOOL),
            (self.user32, "SetWindowDisplayAffinity", [wintypes.HWND, wintypes.DWORD],
             wintypes.BOOL),
            (self.user32, "GetWindowDisplayAffinity",
             [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)], wintypes.BOOL),
            (self.gdi32, "CreateCompatibleDC", [wintypes.HDC], wintypes.HDC),
            (self.gdi32, "CreateDIBSection", [wintypes.HDC, ctypes.POINTER(_BitmapInfo),
             wintypes.UINT, ctypes.POINTER(ctypes.c_void_p), wintypes.HANDLE, wintypes.DWORD],
             wintypes.HBITMAP),
            (self.gdi32, "SelectObject", [wintypes.HDC, wintypes.HGDIOBJ], wintypes.HGDIOBJ),
            (self.gdi32, "BitBlt", [wintypes.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int,
             ctypes.c_int, wintypes.HDC, ctypes.c_int, ctypes.c_int, wintypes.DWORD],
             wintypes.BOOL),
            (self.gdi32, "GdiFlush", [], wintypes.BOOL),
            (self.gdi32, "DeleteObject", [wintypes.HGDIOBJ], wintypes.BOOL),
            (self.gdi32, "DeleteDC", [wintypes.HDC], wintypes.BOOL),
        )
        for library, name, args, result in signatures:
            function = getattr(library, name)
            function.argtypes, function.restype = args, result
            setattr(self, name, function)

    @staticmethod
    def last_error():
        return ctypes.get_last_error()


def _api():
    try:
        return _NativeApi()
    except (OSError, AttributeError):
        raise CaptureError("capture_api_unavailable") from None


def _bounds(bounds):
    if type(bounds) not in (tuple, list) or len(bounds) != 4:
        raise ValueError("Choose explicit (left, top, width, height) crop bounds")
    left, top, width, height = bounds
    if (any(type(value) is not int for value in bounds)
            or not 1 <= width <= MAX_DIMENSION or not 1 <= height <= MAX_DIMENSION
            or width * height > MAX_PIXELS
            or not -(1 << 31) <= left <= (1 << 31) - width - 1
            or not -(1 << 31) <= top <= (1 << 31) - height - 1):
        raise ValueError("Crop bounds must be finite bounded integer pixels")
    return left, top, width, height


def _release(api, resources):
    """Try every owned release; retain only resources without close proof."""
    for key in tuple(resources):
        if not resources[key]:
            resources.pop(key)
    errors = []
    memory, bitmap, screen = (resources.get(key) for key in ("memory", "bitmap", "screen"))
    previous = resources.get("previous")
    if memory and previous:
        try:
            if api.SelectObject(memory, previous) in (None, 0, _INVALID_HANDLE):
                errors.append("restore_bitmap_failed")
            else:
                resources.pop("previous", None)
        except Exception:
            errors.append("restore_bitmap_failed")
    # Destroy the DC before its bitmap, including a failed restoration path.
    # This makes a selected bitmap eligible for deletion after DC destruction.
    if memory:
        try:
            if api.DeleteDC(memory):
                resources.pop("memory", None)
                resources.pop("previous", None)
            else:
                errors.append("delete_dc_failed")
        except Exception:
            errors.append("delete_dc_failed")
    if bitmap:
        try:
            if api.DeleteObject(bitmap):
                resources.pop("bitmap", None)
            else:
                errors.append("delete_bitmap_failed")
        except Exception:
            errors.append("delete_bitmap_failed")
    if screen:
        try:
            if api.ReleaseDC(None, screen):
                resources.pop("screen", None)
            else:
                errors.append("release_screen_failed")
        except Exception:
            errors.append("release_screen_failed")
    if not any(resources.get(key) for key in ("screen", "memory", "bitmap", "previous")):
        resources.clear()
    return errors


def capture_crop(bounds, *, api=None):
    """Read only explicitly selected desktop pixels into immutable BGRA bytes.

    No file is saved. Off-desktop bounds fail before any native DC is opened.
    Cleanup failure withholds the image and blocks another capture until an
    explicit retry confirms release; process death is not graceful close proof.
    """
    selected = _bounds(bounds)
    if not _capture_lock.acquire(blocking=False):
        raise CaptureError("capture_busy")
    try:
        if _pending_cleanup:
            raise CaptureError("capture_cleanup_pending")
        api = _api() if api is None else api
        left, top, width, height = selected
        desktop_left, desktop_top, desktop_width, desktop_height = (
            api.GetSystemMetrics(index) for index in (76, 77, 78, 79))
        if (desktop_width <= 0 or desktop_height <= 0
                or left < desktop_left or top < desktop_top
                or left + width > desktop_left + desktop_width
                or top + height > desktop_top + desktop_height):
            raise CaptureError("crop_outside_desktop")
        resources = {}
        failed = None
        pixels = None
        try:
            resources["screen"] = api.GetDC(None)
            if not resources["screen"]:
                raise CaptureError("screen_dc_failed")
            resources["memory"] = api.CreateCompatibleDC(resources["screen"])
            if not resources["memory"]:
                raise CaptureError("memory_dc_failed")
            info = _BitmapInfo()
            info.header.size = ctypes.sizeof(_BitmapHeader)
            info.header.width, info.header.height = width, -height
            info.header.planes, info.header.bit_count = 1, 32
            info.header.size_image = width * height * 4
            bits = ctypes.c_void_p()
            resources["bitmap"] = api.CreateDIBSection(
                resources["screen"], ctypes.byref(info), 0, ctypes.byref(bits), None, 0)
            if not resources["bitmap"] or not bits.value:
                raise CaptureError("bitmap_failed")
            previous = api.SelectObject(resources["memory"], resources["bitmap"])
            if previous in (None, 0, _INVALID_HANDLE):
                raise CaptureError("select_bitmap_failed")
            resources["previous"] = previous
            if not api.BitBlt(resources["memory"], 0, 0, width, height,
                              resources["screen"], left, top, 0x00CC0020 | 0x40000000):
                raise CaptureError("capture_failed")
            if not api.GdiFlush():
                raise CaptureError("capture_flush_failed")
            pixels = ctypes.string_at(bits, width * height * 4)
        except Exception as error:
            failed = error if isinstance(error, CaptureError) else CaptureError("capture_failed")
        finally:
            cleanup_errors = _release(api, resources)
            if resources:
                # ReleaseDC must run on the thread that acquired this screen DC.
                # Retain the Thread object so a recycled numeric ID cannot match.
                resources["_thread"] = threading.current_thread()
                _pending_cleanup.append((api, resources))
        if cleanup_errors:
            raise CaptureError("capture_cleanup_failed", cleanup_errors=cleanup_errors)
        if failed is not None:
            raise failed
        return DesktopCrop(selected, width, height, pixels)
    finally:
        _capture_lock.release()


def retry_capture_cleanup():
    """Explicitly retry retained GDI releases without reading any screen pixels."""
    if not _capture_lock.acquire(blocking=False):
        return False
    try:
        remaining = []
        clean = True
        for api, resources in _pending_cleanup:
            if resources.get("_thread") is not threading.current_thread():
                clean = False
                remaining.append((api, resources))
                continue
            clean = not _release(api, resources) and clean
            if resources:
                remaining.append((api, resources))
        _pending_cleanup[:] = remaining
        return clean and not remaining
    finally:
        _capture_lock.release()


def set_capture_exclusion(hwnd, enabled=True, *, owner_pid=None, api=None):
    """Set and read back affinity only for a window owned by the selected PID.

    The default is this process. Explicit child ownership is useful for a
    diagnostic controller that already owns that child; PID admission itself
    does not grant authority over an unrelated application's windows.
    """
    if (type(hwnd) is not int or not 1 <= hwnd < _INVALID_HANDLE
            or type(enabled) is not bool
            or owner_pid is not None and (type(owner_pid) is not int
                                         or not 1 <= owner_pid < (1 << 32))):
        raise ValueError("Choose a valid owned HWND, Boolean affinity and process identity")
    expected = os.getpid() if owner_pid is None else owner_pid
    try:
        api = _api() if api is None else api
    except CaptureError as error:
        return AffinityResult(enabled, False, None, 0, False, error.code)
    owner = wintypes.DWORD()
    try:
        thread_id = api.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
        if not thread_id or owner.value != expected:
            return AffinityResult(enabled, False, None, api.last_error(), False,
                                  "window_owner_mismatch")
        target = WDA_EXCLUDEFROMCAPTURE if enabled else WDA_NONE
        if not api.SetWindowDisplayAffinity(hwnd, target):
            return AffinityResult(enabled, False, None, api.last_error(), True,
                                  "set_affinity_failed")
        value = wintypes.DWORD()
        if not api.GetWindowDisplayAffinity(hwnd, ctypes.byref(value)):
            return AffinityResult(enabled, False, None, api.last_error(), True,
                                  "read_affinity_failed")
        matches = value.value == target
        return AffinityResult(enabled, matches, value.value, 0, True,
                              "applied" if matches else "affinity_mismatch")
    except (OSError, TypeError, ValueError, OverflowError):
        return AffinityResult(enabled, False, None, 0, False, "affinity_api_failed")


def client_bounds(hwnd, *, owner_pid=None, api=None):
    """Get this owned window's physical client crop via native coordinate APIs.

    Both client corners are mapped to the screen. The diagnostic does not guess
    physical pixels from Qt logical geometry or a primary monitor's scale.
    """
    if (type(hwnd) is not int or not 1 <= hwnd < _INVALID_HANDLE
            or owner_pid is not None and (type(owner_pid) is not int
                                         or not 1 <= owner_pid < (1 << 32))):
        raise ValueError("Choose a valid owned HWND and process identity")
    api = _api() if api is None else api
    expected = os.getpid() if owner_pid is None else owner_pid
    owner = wintypes.DWORD()
    try:
        if (not api.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
                or owner.value != expected):
            raise CaptureError("window_owner_mismatch")
        rect = wintypes.RECT()
        if not api.GetClientRect(hwnd, ctypes.byref(rect)):
            raise CaptureError("client_bounds_failed")
        first = wintypes.POINT(rect.left, rect.top)
        last = wintypes.POINT(rect.right, rect.bottom)
        if (not api.ClientToScreen(hwnd, ctypes.byref(first))
                or not api.ClientToScreen(hwnd, ctypes.byref(last))):
            raise CaptureError("client_bounds_failed")
        return _bounds((first.x, first.y, last.x - first.x, last.y - first.y))
    except (OSError, TypeError, ValueError, OverflowError):
        raise CaptureError("client_bounds_failed") from None
