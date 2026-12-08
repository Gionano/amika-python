from contextlib import nullcontext
import ctypes
from ctypes import wintypes
import sys

import pytest

from amika.desktop import windows_startup as startup


EXE = r'C:\Program Files\Amika Prototype\Amika.exe'
NAME = 'AmikaPythonPrototype'
RUN = r'Software\Microsoft\Windows\CurrentVersion\Run'


class Registry:
    HKEY_CURRENT_USER = 1
    KEY_QUERY_VALUE = 1
    KEY_SET_VALUE = 2
    KEY_WOW64_64KEY = 256
    REG_SZ = 1

    class Key:
        def __init__(self, access):
            self.access = access

        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

    def __init__(self, exists=True):
        self.exists = exists
        self.values = {'AnotherApp': ('different', self.REG_SZ)}
        self.mutations = []

    def OpenKey(self, root, path, reserved, access):
        assert (root, path, reserved) == (self.HKEY_CURRENT_USER, RUN, 0)
        assert access in (257, 259)
        if not self.exists:
            raise FileNotFoundError
        return self.Key(access)

    def CreateKeyEx(self, root, path, reserved, access):
        self.mutations.append('create')
        self.exists = True
        return self.OpenKey(root, path, reserved, access)

    def QueryValueEx(self, key, name):
        assert name == NAME
        try:
            return self.values[name]
        except KeyError:
            raise FileNotFoundError from None

    def SetValueEx(self, key, name, reserved, kind, command):
        assert (key.access, name, reserved) == (259, NAME, 0)
        self.mutations.append('set')
        self.values[name] = command, kind

    def DeleteValue(self, key, name):
        assert (key.access, name) == (259, NAME)
        self.mutations.append('delete')
        del self.values[name]


@pytest.fixture
def registry(monkeypatch):
    monkeypatch.setattr(startup, '_mutation_lock', nullcontext)
    return Registry(exists=False)


def test_missing_entry_is_opt_in_and_exact_command_is_removed(registry):
    setting = startup.WindowsStartup(EXE, registry)
    assert not setting.registered()
    assert not setting.set_registered(False)
    assert not registry.mutations

    assert setting.set_registered(True)
    assert setting.registered() and setting.set_registered(True)
    assert registry.values[NAME] == (f'"{EXE}"', registry.REG_SZ)
    assert registry.mutations == ['create', 'set']

    assert not startup.WindowsStartup(EXE.lower(), registry).set_registered(False)
    assert not setting.registered() and not setting.set_registered(False)
    assert registry.mutations == ['create', 'set', 'delete']
    assert registry.values == {'AnotherApp': ('different', registry.REG_SZ)}


@pytest.mark.parametrize('value', [
    (r'"C:\Somewhere Else\Amika.exe"', 1),
    (f'"{EXE}" --data-dir test', 1),
    (EXE, 1),
    (f'"{EXE}"', 2),
    (b'garbage', 3),
])
def test_foreign_or_malformed_entry_is_never_modified(registry, value):
    registry.exists = True
    registry.values[NAME] = value
    setting = startup.WindowsStartup(EXE, registry)
    for operation in (setting.registered, lambda: setting.set_registered(True),
                      lambda: setting.set_registered(False)):
        with pytest.raises(startup.StartupConflict):
            operation()
    assert registry.values[NAME] == value
    assert not registry.mutations


@pytest.mark.parametrize('path', [r'Amika.exe', r'C:\Amika\python.exe', 'C:\\"Amika.exe',
                                  'C:\\' + ('👾' * 130) + r'\Amika.exe'])
def test_rejects_invalid_launcher_commands(registry, path):
    with pytest.raises(ValueError):
        startup.WindowsStartup(path, registry)


@pytest.mark.skipif(sys.platform != 'win32', reason='Requires Windows command-line and mutex APIs')
def test_native_mutex_and_quoted_command_without_a_sign_in_entry():
    registry = Registry()
    executable = r'C:\Program Files\Amika 試験\Amika.exe'
    setting = startup.WindowsStartup(executable, registry)
    assert setting.set_registered(True)
    command, _ = registry.values[NAME]
    parse = ctypes.windll.shell32.CommandLineToArgvW
    parse.argtypes = (wintypes.LPCWSTR, ctypes.POINTER(ctypes.c_int))
    parse.restype = ctypes.POINTER(wintypes.LPWSTR)
    free = ctypes.windll.kernel32.LocalFree
    free.argtypes = (wintypes.HLOCAL,)
    free.restype = wintypes.HLOCAL
    argc = ctypes.c_int()
    argv = parse(command, ctypes.byref(argc))
    assert argv
    try:
        assert list(argv[:argc.value]) == [executable]
    finally:
        free(argv)
    assert not setting.set_registered(False)
