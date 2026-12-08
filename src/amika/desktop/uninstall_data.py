"""Remove the current Windows user's default prototype data."""

from contextlib import ExitStack, contextmanager
import ctypes
from ctypes import wintypes
import os
from pathlib import Path
import stat
from uuid import UUID

from amika.core.paths import PROTOTYPE_DATA_DIRECTORY


# Inno Setup also checks this marker before entering uninstall.
_RUNNING = r"Local\AmikaPythonPrototype.Launcher"
_RELEASE_RUNNING = r"Local\Amika.Launcher"
_UNINSTALL_LOCK = _RUNNING + ".UninstallLock"
_ERROR_ALREADY_EXISTS = 183
_launcher_marker = None


def _running_marker(*, prototype=True):
    return _RUNNING if prototype else _RELEASE_RUNNING


@contextmanager
def _launcher_gate(*, prototype=True):
    api = ctypes.WinDLL("kernel32", use_last_error=True)
    api.CreateMutexW.argtypes = (wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR)
    api.CreateMutexW.restype = wintypes.HANDLE
    api.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
    api.WaitForSingleObject.restype = wintypes.DWORD
    api.ReleaseMutex.argtypes = api.CloseHandle.argtypes = (wintypes.HANDLE,)
    lock_name = _running_marker(prototype=prototype) + ".UninstallLock"
    handle = api.CreateMutexW(None, False, lock_name)
    if not handle:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        if api.WaitForSingleObject(handle, 2000) not in (0, 0x80):
            raise OSError("Amika data is in use.")
        try:
            yield api
        finally:
            api.ReleaseMutex(handle)
    finally:
        api.CloseHandle(handle)


def hold_launcher_marker(*, prototype=True):
    """Keep the process marker through shutdown, including native teardown."""
    global _launcher_marker
    with _launcher_gate(prototype=prototype) as api:
        if _launcher_marker is None:
            _launcher_marker = api.CreateMutexW(None, False, _running_marker(prototype=prototype))
            if not _launcher_marker:
                _launcher_marker = None
                raise ctypes.WinError(ctypes.get_last_error())


def _local_appdata():
    folder = UUID("f1b32785-6fba-4fcf-9d55-7b8e7f157091")  # FOLDERID_LocalAppData
    folder_id = (ctypes.c_ubyte * 16).from_buffer_copy(folder.bytes_le)
    shell = ctypes.WinDLL("shell32")
    shell.SHGetKnownFolderPath.argtypes = (
        wintypes.LPVOID, wintypes.DWORD, wintypes.HANDLE, ctypes.POINTER(wintypes.LPWSTR))
    shell.SHGetKnownFolderPath.restype = ctypes.c_long
    ole = ctypes.WinDLL("ole32")
    ole.CoTaskMemFree.argtypes = (wintypes.LPVOID,)
    ole.CoTaskMemFree.restype = None
    path = wintypes.LPWSTR()
    try:
        if shell.SHGetKnownFolderPath(ctypes.byref(folder_id), 0, None, ctypes.byref(path)) or not path.value:
            raise OSError("Windows Local AppData is unavailable.")
        return Path(path.value)
    finally:
        ole.CoTaskMemFree(path)


class _AttributeTag(ctypes.Structure):
    _fields_ = [("attributes", wintypes.DWORD), ("reparse_tag", wintypes.DWORD)]


def _extended_path(path):
    return "\\\\?\\" + str(path)


class _WindowsRemoval:
    def __init__(self):
        self.api = api = ctypes.WinDLL("kernel32", use_last_error=True)
        api.CreateFileW.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                                    wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE)
        api.CreateFileW.restype = wintypes.HANDLE
        api.CloseHandle.argtypes = (wintypes.HANDLE,)
        api.CloseHandle.restype = wintypes.BOOL
        for name in ("GetFileInformationByHandleEx", "SetFileInformationByHandle"):
            function = getattr(api, name)
            function.argtypes = (wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD)
            function.restype = wintypes.BOOL

    @contextmanager
    def open_node(self, path, *, delete=False):
        access = 0x80 | (0x10000 if delete else 0x1)  # READ_ATTRIBUTES, DELETE or LIST_DIRECTORY
        # Excluding delete sharing pins each ancestor during path lookup.
        share = 0x1 if delete else 0x1 | 0x2
        handle = self.api.CreateFileW(_extended_path(path), access, share, None, 3,
                                      0x00200000 | 0x02000000, None)  # OPEN_REPARSE_POINT, BACKUP_SEMANTICS
        if handle in (None, ctypes.c_void_p(-1).value):
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            info = _AttributeTag()
            if not self.api.GetFileInformationByHandleEx(handle, 9, ctypes.byref(info), ctypes.sizeof(info)):
                raise ctypes.WinError(ctypes.get_last_error())
            yield handle, info.attributes
        finally:
            if not self.api.CloseHandle(handle):
                raise ctypes.WinError(ctypes.get_last_error())

    def remove_node(self, path, *, root=False):
        try:
            with self.open_node(path, delete=True) as (handle, attributes):
                directory = bool(attributes & stat.FILE_ATTRIBUTE_DIRECTORY)
                redirected = bool(attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT)
                if root and (not directory or redirected):
                    raise OSError("The default prototype directory was redirected or replaced.")
                if directory and not redirected:
                    with os.scandir(_extended_path(path)) as entries:
                        for entry in entries:
                            self.remove_node(path / entry.name)
                # A reparse point is removed by handle without entering its target.
                # IGNORE_READONLY_ATTRIBUTE avoids changing the attributes of a hard link's target.
                disposition = wintypes.DWORD(0x1 | 0x10)
                if not self.api.SetFileInformationByHandle(handle, 21, ctypes.byref(disposition),
                                                           ctypes.sizeof(disposition)):
                    raise ctypes.WinError(ctypes.get_last_error())
        except FileNotFoundError:
            return


def _remove_prototype_data(local_appdata, *, prototype=True):
    if (not local_appdata.is_absolute() or len(local_appdata.drive) != 2
            or local_appdata.parent == local_appdata or ".." in local_appdata.parts):
        raise OSError("Windows Local AppData is not a local directory.")
    root = local_appdata / (PROTOTYPE_DATA_DIRECTORY if prototype else "Amika")
    removal = _WindowsRemoval()
    with ExitStack() as pins:
        for ancestor in (*reversed(local_appdata.parents), local_appdata):
            _, attributes = pins.enter_context(removal.open_node(ancestor))
            if not attributes & stat.FILE_ATTRIBUTE_DIRECTORY or attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                raise OSError("Windows Local AppData is redirected.")
        removal.remove_node(root, root=True)
        try:
            os.lstat(_extended_path(root))
        except FileNotFoundError:
            return
        raise OSError("Some Amika data remains.")


def remove_current_user_data(*, prototype=True):
    """Accept only the OS-provided Local AppData directory for the invoking user."""
    with _launcher_gate(prototype=prototype) as api:
        ctypes.set_last_error(0)
        marker = api.CreateMutexW(None, False, _running_marker(prototype=prototype))
        error = ctypes.get_last_error()
        if not marker:
            raise ctypes.WinError(error)
        api.CloseHandle(marker)
        if error == _ERROR_ALREADY_EXISTS:
            raise OSError("Close Amika before removing its data.")
        _remove_prototype_data(_local_appdata(), prototype=prototype)
