"""Deterministic unit tests for Windows WorkerW live-wallpaper parenting."""

from __future__ import annotations

import pytest

from amika.desktop.wallpaper import (
    GWL_STYLE,
    HWND_TOPMOST,
    WS_CHILD,
    WS_EX_NOACTIVATE,
    WS_EX_TOOLWINDOW,
    WS_EX_TOPMOST,
    WS_POPUP,
    WallpaperError,
    attach_to_wallpaper,
    detach_from_wallpaper,
    find_wallpaper_host,
)


class FakeWin32:
    def __init__(self, *, pid=1234, progman=100, shell_host=200, workerw=300, child_workerw=0):
        self.pid = pid
        self.progman = progman
        self.shell_host = shell_host
        self.workerw = workerw
        self.child_workerw = child_workerw
        self.windows = {progman, shell_host, workerw, 555} - {0}
        self.parents = {555: 0}
        self.styles = {555: WS_POPUP}
        self.ex_styles = {555: WS_EX_TOPMOST}
        self.pos_calls = []
        self.redraw_calls = []
        self.messages = []
        self.fail_set_parent = False
        self._last_error = 0

    def last_error(self):
        return self._last_error

    def FindWindowW(self, cls, title):
        return self.progman if cls == "Progman" else 0

    def FindWindowExW(self, parent, after, cls, title):
        if cls == "SHELLDLL_DefView" and parent == self.shell_host:
            return 900
        if cls == "WorkerW" and parent == 0 and after == self.shell_host:
            return self.workerw
        if cls == "WorkerW" and parent == self.progman and after == 0:
            return self.child_workerw
        return 0

    def EnumWindows(self, callback, lparam):
        for hwnd in (self.progman, self.shell_host):
            if hwnd and not callback(hwnd, lparam):
                break
        return 1

    def SendMessageTimeoutW(self, hwnd, msg, wp, lp, flags, timeout, result_ptr):
        self.messages.append((hwnd, msg, wp, lp))
        return 1

    def IsWindow(self, hwnd):
        return hwnd in self.windows

    def GetWindowThreadProcessId(self, hwnd, pid_ptr):
        pid_ptr._obj.value = self.pid
        return 1

    def GetParent(self, hwnd):
        return self.parents.get(hwnd, 0)

    def SetParent(self, hwnd, new_parent):
        if self.fail_set_parent:
            self._last_error = 5
            return 0
        old = self.parents.get(hwnd, 0)
        self.parents[hwnd] = new_parent
        self._last_error = 0
        return old

    def GetWindowLongPtrW(self, hwnd, idx):
        return self.styles[hwnd] if idx == GWL_STYLE else self.ex_styles[hwnd]

    def SetWindowLongPtrW(self, hwnd, idx, val):
        target = self.styles if idx == GWL_STYLE else self.ex_styles
        old = target[hwnd]
        target[hwnd] = val
        return old

    def SetWindowPos(self, hwnd, after, x, y, w, h, flags):
        self.pos_calls.append((hwnd, after, x, y, w, h, flags))
        return 1

    def RedrawWindow(self, hwnd, rect, rgn, flags):
        self.redraw_calls.append((hwnd, flags))
        return 1


def test_find_wallpaper_host_discovers_workerw_behind_shell_view():
    api = FakeWin32()
    assert find_wallpaper_host(api=api) == 300
    assert api.messages and api.messages[0][1] == 0x052C


def test_find_wallpaper_host_falls_back_to_progman_child_on_win11_24h2():
    api = FakeWin32(workerw=0, child_workerw=404)
    assert find_wallpaper_host(api=api) == 404


def test_attach_and_detach_preserve_styles_parent_and_refresh():
    api = FakeWin32(pid=4242)
    saved = attach_to_wallpaper(555, bounds=(0, 0, 1920, 1080), expected_pid=4242, api=api)
    assert saved.worker_hwnd == 300
    assert api.parents[555] == 300
    assert (api.styles[555] & WS_CHILD) and not (api.styles[555] & WS_POPUP)
    assert (api.ex_styles[555] & (WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE)) and not (api.ex_styles[555] & WS_EX_TOPMOST)
    assert api.pos_calls[-1][2:6] == (0, 0, 1920, 1080)
    assert api.redraw_calls[-1][0] == 300

    assert detach_from_wallpaper(saved, bounds=(100, 100, 420, 620), topmost=True, expected_pid=4242, api=api)
    assert api.parents[555] == 0
    assert api.styles[555] == WS_POPUP
    assert api.ex_styles[555] == WS_EX_TOPMOST
    assert api.pos_calls[-1][1] == HWND_TOPMOST
    assert api.pos_calls[-1][2:6] == (100, 100, 420, 620)


def test_attach_rejects_wrong_owner_and_rolls_back_on_set_parent_failure():
    api = FakeWin32(pid=1111)
    with pytest.raises(WallpaperError) as err:
        attach_to_wallpaper(555, expected_pid=9999, api=api)
    assert err.value.code == "window_owner_mismatch"

    api.fail_set_parent = True
    with pytest.raises(WallpaperError) as err2:
        attach_to_wallpaper(555, expected_pid=1111, api=api)
    assert err2.value.code == "set_parent_failed"
    assert api.styles[555] == WS_POPUP
    assert api.ex_styles[555] == WS_EX_TOPMOST
