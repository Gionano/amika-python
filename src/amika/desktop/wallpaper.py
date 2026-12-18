"""Windows WorkerW live-wallpaper parenting for owned desktop avatar windows."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
from dataclasses import dataclass
import os


GWL_STYLE = -16
GWL_EXSTYLE = -20
WS_CHILD = 0x40000000
WS_POPUP = 0x80000000
WS_EX_TOPMOST = 0x00000008
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_NOACTIVATE = 0x08000000
SWP_NOSIZE = 0x0001
SWP_NOMOVE = 0x0002
SWP_NOZORDER = 0x0004
SWP_NOACTIVATE = 0x0010
SWP_FRAMECHANGED = 0x0020
SWP_SHOWWINDOW = 0x0040
HWND_TOP = 0
HWND_TOPMOST = -1
HWND_NOTOPMOST = -2
SMTO_NORMAL = 0x0000
WM_SPAWN_WORKERW = 0x052C
RDW_INVALIDATE = 0x0001
RDW_ERASE = 0x0004
RDW_ALLCHILDREN = 0x0080
RDW_UPDATENOW = 0x0100

_ENUM_PROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)


class WallpaperError(RuntimeError):
    def __init__(self, code: str, winerror: int = 0):
        self.code = code
        self.winerror = winerror
        super().__init__(f"{code} (winerror={winerror})" if winerror else code)


@dataclass(frozen=True)
class SavedWindowState:
    hwnd: int
    parent_hwnd: int
    style: int
    ex_style: int
    worker_hwnd: int


class _NativeApi:
    def __init__(self):
        if os.name != "nt":
            raise WallpaperError("windows_required")
        self.user32 = ctypes.WinDLL("user32", use_last_error=True)
        long_ptr = ctypes.c_ssize_t
        get_wl = "GetWindowLongPtrW" if hasattr(self.user32, "GetWindowLongPtrW") else "GetWindowLongW"
        set_wl = "SetWindowLongPtrW" if hasattr(self.user32, "SetWindowLongPtrW") else "SetWindowLongW"
        signatures = (
            ("FindWindowW", [wintypes.LPCWSTR, wintypes.LPCWSTR], wintypes.HWND),
            ("FindWindowExW", [wintypes.HWND, wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR], wintypes.HWND),
            ("EnumWindows", [_ENUM_PROC, wintypes.LPARAM], wintypes.BOOL),
            ("SendMessageTimeoutW", [
                wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM,
                wintypes.UINT, wintypes.UINT, ctypes.POINTER(ctypes.c_size_t),
            ], ctypes.c_ssize_t),
            ("GetWindowThreadProcessId", [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)], wintypes.DWORD),
            ("IsWindow", [wintypes.HWND], wintypes.BOOL),
            ("GetParent", [wintypes.HWND], wintypes.HWND),
            ("SetParent", [wintypes.HWND, wintypes.HWND], wintypes.HWND),
            ("SetWindowPos", [
                wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
                ctypes.c_int, ctypes.c_int, wintypes.UINT,
            ], wintypes.BOOL),
            ("RedrawWindow", [wintypes.HWND, ctypes.c_void_p, wintypes.HRGN, wintypes.UINT], wintypes.BOOL),
            (get_wl, [wintypes.HWND, ctypes.c_int], long_ptr),
            (set_wl, [wintypes.HWND, ctypes.c_int, long_ptr], long_ptr),
        )
        for name, args, restype in signatures:
            fn = getattr(self.user32, name)
            fn.argtypes, fn.restype = args, restype
            setattr(self, name, fn)
        self.GetWindowLongPtrW = getattr(self, get_wl)
        self.SetWindowLongPtrW = getattr(self, set_wl)

    @staticmethod
    def last_error() -> int:
        return ctypes.get_last_error()


def _api(api=None):
    if api is not None:
        return api
    try:
        return _NativeApi()
    except (OSError, AttributeError):
        raise WallpaperError("wallpaper_api_unavailable") from None


def _validate_hwnd(hwnd: int, api, *, expected_pid: int | None = None) -> int:
    if type(hwnd) is not int or hwnd <= 0:
        raise WallpaperError("invalid_hwnd")
    if not api.IsWindow(hwnd):
        raise WallpaperError("window_not_found")
    if expected_pid is not None:
        pid = wintypes.DWORD(0)
        api.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if int(pid.value) != expected_pid:
            raise WallpaperError("window_owner_mismatch")
    return hwnd


def find_wallpaper_host(*, api=None) -> int:
    """Locate the WorkerW window behind Windows desktop icons (SHELLDLL_DefView)."""
    win = _api(api)
    progman = int(win.FindWindowW("Progman", None) or 0)
    if not progman:
        raise WallpaperError("progman_not_found", win.last_error())
    result = ctypes.c_size_t(0)
    win.SendMessageTimeoutW(progman, WM_SPAWN_WORKERW, 0xD, 0x1, SMTO_NORMAL, 1000, ctypes.byref(result))
    found = [0]

    def _visit(top_hwnd, _lparam):
        shell = int(win.FindWindowExW(top_hwnd, 0, "SHELLDLL_DefView", None) or 0)
        if shell:
            worker = int(win.FindWindowExW(0, top_hwnd, "WorkerW", None) or 0)
            if worker:
                found[0] = worker
                return False
        return True

    callback = _ENUM_PROC(_visit)
    win.EnumWindows(callback, 0)
    if not found[0]:
        # Windows 11 24H2+ can host WorkerW as a direct child of Progman.
        found[0] = int(win.FindWindowExW(progman, 0, "WorkerW", None) or 0)
    if not found[0]:
        raise WallpaperError("workerw_not_found", win.last_error())
    return found[0]


def attach_to_wallpaper(
    hwnd: int,
    *,
    bounds: tuple[int, int, int, int] | None = None,
    expected_pid: int | None = None,
    api=None,
) -> SavedWindowState:
    """Attach an owned window behind desktop icons and return its prior state."""
    win = _api(api)
    _validate_hwnd(hwnd, win, expected_pid=expected_pid)
    worker = find_wallpaper_host(api=win)
    prev_parent = int(win.GetParent(hwnd) or 0)
    prev_style = int(win.GetWindowLongPtrW(hwnd, GWL_STYLE))
    prev_ex = int(win.GetWindowLongPtrW(hwnd, GWL_EXSTYLE))

    new_style = (prev_style & ~WS_POPUP) | WS_CHILD
    new_ex = (prev_ex & ~WS_EX_TOPMOST) | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE
    win.SetWindowLongPtrW(hwnd, GWL_STYLE, new_style)
    win.SetWindowLongPtrW(hwnd, GWL_EXSTYLE, new_ex)
    if not win.SetParent(hwnd, worker) and win.last_error():
        win.SetWindowLongPtrW(hwnd, GWL_STYLE, prev_style)
        win.SetWindowLongPtrW(hwnd, GWL_EXSTYLE, prev_ex)
        raise WallpaperError("set_parent_failed", win.last_error())

    flags = SWP_NOACTIVATE | SWP_FRAMECHANGED | SWP_SHOWWINDOW
    if bounds is not None:
        x, y, w, h = bounds
        win.SetWindowPos(hwnd, HWND_TOP, int(x), int(y), int(w), int(h), flags)
    else:
        win.SetWindowPos(hwnd, HWND_TOP, 0, 0, 0, 0, flags | SWP_NOMOVE | SWP_NOSIZE)
    win.RedrawWindow(worker, None, None, RDW_INVALIDATE | RDW_ERASE | RDW_ALLCHILDREN | RDW_UPDATENOW)
    return SavedWindowState(
        hwnd=hwnd,
        parent_hwnd=prev_parent,
        style=prev_style,
        ex_style=prev_ex,
        worker_hwnd=worker,
    )


def detach_from_wallpaper(
    saved: SavedWindowState,
    *,
    bounds: tuple[int, int, int, int] | None = None,
    topmost: bool = True,
    expected_pid: int | None = None,
    api=None,
) -> bool:
    """Restore a wallpaper-parented window back to a floating desktop window."""
    win = _api(api)
    if not win.IsWindow(saved.hwnd):
        return False
    _validate_hwnd(saved.hwnd, win, expected_pid=expected_pid)
    win.SetParent(saved.hwnd, saved.parent_hwnd)
    win.SetWindowLongPtrW(saved.hwnd, GWL_STYLE, saved.style)
    win.SetWindowLongPtrW(saved.hwnd, GWL_EXSTYLE, saved.ex_style)
    z_order = HWND_TOPMOST if topmost else HWND_NOTOPMOST
    flags = SWP_NOACTIVATE | SWP_FRAMECHANGED | SWP_SHOWWINDOW
    if bounds is not None:
        x, y, w, h = bounds
        win.SetWindowPos(saved.hwnd, z_order, int(x), int(y), int(w), int(h), flags)
    else:
        win.SetWindowPos(saved.hwnd, z_order, 0, 0, 0, 0, flags | SWP_NOMOVE | SWP_NOSIZE)
    if saved.worker_hwnd and win.IsWindow(saved.worker_hwnd):
        win.RedrawWindow(saved.worker_hwnd, None, None, RDW_INVALIDATE | RDW_ERASE | RDW_ALLCHILDREN | RDW_UPDATENOW)
    return True
