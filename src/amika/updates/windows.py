"""Windows registration, owner identity and launch gates for the updater."""

from contextlib import contextmanager
import ctypes as C
from ctypes import wintypes as W
import os
from pathlib import Path
import subprocess
import sys
import time

from .manifest import UpdateError
from .store import plain_path

APP_IDS = {'prototype': '{95A862BF-6F5C-48A2-BB95-5D131D06E91A}',
           'stable': '{E6F4C8A2-7D3B-4B9E-9A12-5C8F1D3E7B42}'}
MUTEX = {'prototype': r'Local\AmikaPythonPrototype.Launcher', 'stable': r'Local\Amika.Launcher'}


def registered(channel, expected_version):
    """Use only the same per-user, x64 Inno registration checked by Setup."""
    import winreg
    subkey = 'Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\' + APP_IDS[channel] + '_is1'
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, subkey, 0,
                        winreg.KEY_READ | winreg.KEY_WOW64_64KEY) as key:
        folder, kind = winreg.QueryValueEx(key, 'InstallLocation')
        version, version_kind = winreg.QueryValueEx(key, 'DisplayVersion')
    if (kind != winreg.REG_SZ or version_kind != winreg.REG_SZ or version != expected_version
            or not folder or not Path(folder).is_absolute() or folder.startswith('\\\\')):
        raise UpdateError('registration')
    app = Path(folder) / 'Amika.exe'
    plain_path(app.parent, directory=True)
    plain_path(app)
    return app


def _kernel():
    api = C.WinDLL('kernel32', use_last_error=True)
    for name, result, args in (
        ('GetNamedPipeServerProcessId', W.BOOL, [W.HANDLE, C.POINTER(W.DWORD)]),
        ('OpenProcess', W.HANDLE, [W.DWORD, W.BOOL, W.DWORD]),
        ('QueryFullProcessImageNameW', W.BOOL, [W.HANDLE, W.DWORD, W.LPWSTR, C.POINTER(W.DWORD)]),
        ('WaitForSingleObject', W.DWORD, [W.HANDLE, W.DWORD]),
        ('GetExitCodeProcess', W.BOOL, [W.HANDLE, C.POINTER(W.DWORD)]),
        ('OpenMutexW', W.HANDLE, [W.DWORD, W.BOOL, W.LPCWSTR]),
        ('CloseHandle', W.BOOL, [W.HANDLE]),
        ('SetDllDirectoryW', W.BOOL, [W.LPCWSTR]),
    ):
        routine = getattr(api, name)
        routine.argtypes, routine.restype = args, result
    return api


@contextmanager
def owning_process(expected_app):
    """Bind both inherited pipes to the registered launcher and hold its process handle."""
    import msvcrt
    api = _kernel()
    owner = W.DWORD()
    for stream in (sys.stdin, sys.stdout):
        pid = W.DWORD()
        handle = msvcrt.get_osfhandle(stream.fileno())
        if (not api.GetNamedPipeServerProcessId(handle, C.byref(pid)) or not pid.value
                or owner.value and owner.value != pid.value):
            raise UpdateError('owner')
        owner = pid
    handle = api.OpenProcess(0x100000 | 0x1000, False, owner)
    if not handle:
        raise UpdateError('owner')
    try:
        buffer, count = C.create_unicode_buffer(32768), W.DWORD(32768)
        if (not api.QueryFullProcessImageNameW(handle, 0, buffer, C.byref(count))
                or Path(buffer.value) != expected_app):
            raise UpdateError('owner')

        def exited_cleanly():
            code = W.DWORD()
            return (api.WaitForSingleObject(handle, 60000) == 0
                    and bool(api.GetExitCodeProcess(handle, C.byref(code))) and code.value == 0)
        yield exited_cleanly
    finally:
        api.CloseHandle(handle)


def wait_for_launcher(channel, timeout=30):
    api = _kernel()
    end = time.monotonic() + timeout
    while True:
        marker = api.OpenMutexW(0x100000, False, MUTEX[channel])
        if not marker:
            if C.get_last_error() == 2:  # ERROR_FILE_NOT_FOUND
                return
            raise UpdateError('busy')
        api.CloseHandle(marker)
        if time.monotonic() >= end:
            raise UpdateError('busy')
        time.sleep(.25)


def spawn(command, *, pipes=False):
    """A fresh PyInstaller instance must not reuse its parent's extraction directory."""
    api = _kernel()
    if not api.SetDllDirectoryW(None):
        raise UpdateError('handoff')
    try:
        env = dict(os.environ, PYINSTALLER_RESET_ENVIRONMENT='1')
        io = subprocess.PIPE if pipes else subprocess.DEVNULL
        return subprocess.Popen([str(item) for item in command], stdin=io, stdout=io,
                                stderr=subprocess.DEVNULL, cwd=Path(command[0]).parent,
                                env=env, close_fds=True, creationflags=subprocess.CREATE_NO_WINDOW)
    finally:
        if getattr(sys, 'frozen', False):
            api.SetDllDirectoryW(sys._MEIPASS)
