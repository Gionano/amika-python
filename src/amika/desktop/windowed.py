"""Process setup shared by the Windows GUI executables."""

import ctypes
import os
import sys


def ensure_streams():
    # A windowed bootloader can leave these as None. Libraries and spawned
    # workers may still call write(), flush() or fileno() on them.
    for name in ('stdout', 'stderr'):
        if getattr(sys, name) is None:
            setattr(sys, name, open(os.devnull, 'w', encoding='utf-8'))


def set_taskbar_identity(*, prototype):
    if sys.platform != 'win32' or not getattr(sys, 'frozen', False):
        return
    app_id = 'Amika.Desktop.Prototype' if prototype else 'Amika.Desktop'
    try:
        register = ctypes.OleDLL('shell32').SetCurrentProcessExplicitAppUserModelID
        register.argtypes = (ctypes.c_wchar_p,)
        register(app_id)
    except (AttributeError, OSError):
        # Windows can still use the executable's own identity.
        pass


def show_startup_error():
    """Avoid exposing exception text even when Qt cannot be loaded."""
    try:
        ctypes.windll.user32.MessageBoxW(
            None, 'Amika stopped unexpectedly. Restart the app. If this repeats, check '
            'logs/crash.jsonl in the Amika data folder.', 'Amika', 0x10)
    except (AttributeError, OSError):
        pass
