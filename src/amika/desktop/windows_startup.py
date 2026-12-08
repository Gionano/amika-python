"""Opt-in current-user Windows sign-in registration for the bundled launcher."""

from contextlib import contextmanager
import ctypes
from ctypes import wintypes
import ntpath
from pathlib import PureWindowsPath
import sys


_RUN_KEY = r'Software\Microsoft\Windows\CurrentVersion\Run'
_VALUE_NAME = 'AmikaPythonPrototype'


class StartupConflict(OSError):
    """The registry value contains a different command or value type."""


@contextmanager
def _mutation_lock():
    # The tray and uninstaller share the lock across launcher instances.
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.CreateMutexW.argtypes = (wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR)
    kernel.CreateMutexW.restype = wintypes.HANDLE
    kernel.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
    kernel.WaitForSingleObject.restype = wintypes.DWORD
    kernel.ReleaseMutex.argtypes = kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
    handle = kernel.CreateMutexW(None, False, r'Global\AmikaPythonPrototype.WindowsStartup')
    if not handle:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        if kernel.WaitForSingleObject(handle, 2000) not in (0, 0x80):
            raise OSError('Could not lock Windows startup registration.')
        try:
            yield
        finally:
            kernel.ReleaseMutex(handle)
    finally:
        kernel.CloseHandle(handle)


class WindowsStartup:
    def __init__(self, executable, registry=None):
        path = PureWindowsPath(executable)
        command = f'"{executable}"'
        if (not path.is_absolute() or path.name.lower() != 'amika.exe'
                or any(char in executable for char in ('"', '\x00', '\r', '\n'))
                or len(command.encode('utf-16-le')) // 2 >= 260):
            raise ValueError('The launcher path is invalid for Windows startup.')
        if registry is None:
            import winreg as registry
        self._registry = registry
        self._command = command

    def _registered(self, key):
        registry = self._registry
        try:
            command, kind = registry.QueryValueEx(key, _VALUE_NAME)
        except FileNotFoundError:
            return False
        if (kind != registry.REG_SZ or not isinstance(command, str)
                or ntpath.normcase(command) != ntpath.normcase(self._command)):
            raise StartupConflict('The Windows startup entry belongs to another command.')
        return True

    def registered(self):
        registry = self._registry
        access = registry.KEY_QUERY_VALUE | registry.KEY_WOW64_64KEY
        try:
            with registry.OpenKey(registry.HKEY_CURRENT_USER, _RUN_KEY, 0, access) as key:
                return self._registered(key)
        except FileNotFoundError:
            return False

    def set_registered(self, enabled):
        registry = self._registry
        access = registry.KEY_QUERY_VALUE | registry.KEY_SET_VALUE | registry.KEY_WOW64_64KEY
        with _mutation_lock():
            try:
                key = registry.OpenKey(registry.HKEY_CURRENT_USER, _RUN_KEY, 0, access)
            except FileNotFoundError:
                if not enabled:
                    return False
                key = registry.CreateKeyEx(registry.HKEY_CURRENT_USER, _RUN_KEY, 0, access)
            with key:
                registered = self._registered(key)
                if enabled and not registered:
                    registry.SetValueEx(key, _VALUE_NAME, 0, registry.REG_SZ, self._command)
                elif registered and not enabled:
                    try:
                        registry.DeleteValue(key, _VALUE_NAME)
                    except FileNotFoundError:
                        pass
                return self._registered(key)


def frozen_windows_startup():
    if sys.platform != 'win32' or not getattr(sys, 'frozen', False):
        return None
    try:
        return WindowsStartup(sys.executable)
    except ValueError:
        return None
