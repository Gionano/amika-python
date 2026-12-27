"""Bind Qt, PyOpenGL and Cubism to Qt's llvmpipe driver in one renderer child."""

from contextlib import ExitStack, contextmanager
import ctypes
from ctypes import wintypes
import os
from pathlib import Path
import shutil
import sys
import sysconfig
import tempfile

from .physics import _pin_cache, _windows_directory
from .scene_frames import DEFAULT_SCENE_HEIGHT, DEFAULT_SCENE_WIDTH, SCENE_FRAME_INTERVAL_NS
from .snapshot import _hash_stream, _read_pin


# The PySide6 Essentials 6.12.0 Windows x64 wheel's opengl32sw.dll.
MESA_SHA256 = "18aedc7a4b610f53bcc7b7a5c5ed9293c7e86f030e3273ad54ed3bb1ebd36702"
MESA_SIZE = 20_639_544
_PLATFORM = "amika-software-wgl"
_driver = None


class SoftwareSceneResolution:
    """Reduce the chat framebuffer when sustained CPU drawing misses its deadlines."""

    _HEIGHTS = (DEFAULT_SCENE_HEIGHT, 768, 640, 512)

    def __init__(self):
        self._level = 0
        self.reset_window()

    @property
    def size(self):
        height = self._HEIGHTS[self._level]
        return round(DEFAULT_SCENE_WIDTH * height / DEFAULT_SCENE_HEIGHT), height

    def reset_window(self):
        self._first_start = 0
        self._count = 0
        self._busy = 0

    def frame_completed(self, started_ns, finished_ns):
        if self._level == len(self._HEIGHTS) - 1:
            return False
        if self._count == 0:
            self._first_start = started_ns
        self._count += 1
        if finished_ns - started_ns > SCENE_FRAME_INTERVAL_NS * 2 // 3:
            self._busy += 1
        if self._count < 24:
            return False

        # A slow producer can benefit from fewer pixels. Occasional scheduling
        # delays and time spent hidden should not soften an otherwise sharp image.
        elapsed = started_ns - self._first_start
        late = elapsed > (self._count - 1) * SCENE_FRAME_INTERVAL_NS * 106 // 100
        reduce = late and self._busy >= self._count // 2
        self.reset_window()
        if reduce:
            # Retain the working size across desktop/scene switches. A new
            # renderer session starts its own measurements at full resolution.
            self._level += 1
        return reduce


def _verify(stream):
    if _hash_stream(stream, limit=MESA_SIZE) != (MESA_SIZE, MESA_SHA256):
        raise ValueError("The bundled software OpenGL library does not match its distribution.")


def _stage_source_driver(alias):
    # Windows resolves the native Cubism extension's OPENGL32.dll import by
    # basename. Production ships the alias already. Source runs build the same
    # file from the installed wheel in the explicitly selected application cache.
    source = Path(sysconfig.get_path("platlib")) / "PySide6" / "opengl32sw.dll"
    with _read_pin(source) as original:
        _verify(original)
        fd, temporary_name = tempfile.mkstemp(dir=alias.parent, prefix=".opengl-")
        temporary = Path(temporary_name)
        try:
            with os.fdopen(fd, "wb") as output:
                shutil.copyfileobj(original, output)
            try:
                # Windows rename fails if a concurrent renderer has published
                # the alias. Both workers verify the winner before loading.
                temporary.rename(alias)
            except FileExistsError:
                pass
        finally:
            temporary.unlink(missing_ok=True)


@contextmanager
def _verified_driver(cache_root):
    frozen = getattr(sys, "frozen", False)
    if frozen:
        directory = Path(sys._MEIPASS) / "amika" / "software-gl"
    else:
        root = Path(cache_root)
        if not root.is_absolute() or ".." in root.parts:
            raise ValueError("An absolute avatar cache is required for software OpenGL.")
        directory = root / ("software-gl-" + MESA_SHA256[:12])
    alias = directory / "opengl32.dll"
    with ExitStack() as pins:
        if frozen:
            pins.enter_context(_pin_cache(directory, writable_ancestors=True))
        else:
            pins.enter_context(_pin_cache(root, create=True, writable_ancestors=True))
            directory.mkdir(exist_ok=True)
            # A read-only directory share blocks even our own atomic rename.
            # Deny deletion of the directory, while allowing concurrent publishers.
            if os.name == "nt":
                pins.enter_context(_windows_directory(directory, share_write=True))
            else:
                pins.enter_context(_pin_cache(directory, writable_ancestors=True))
            if not alias.exists():
                _stage_source_driver(alias)
        with _read_pin(alias, snapshot_file=True) as pinned:
            _verify(pinned)
            yield alias


def software_platform():
    """PyOpenGL platform factory invoked before its GL functions are bound."""
    from OpenGL.platform.win32 import Win32Platform

    platform = Win32Platform()
    platform.GL = _driver
    return platform


@contextmanager
def use_software_opengl(cache_root):
    """Initialize once before any graphics imports in a disposable Windows worker."""
    global _driver
    if os.name != "nt":
        raise RuntimeError("Software OpenGL requires Windows.")
    get_module = ctypes.WinDLL("kernel32", use_last_error=True).GetModuleHandleW
    get_module.argtypes = [wintypes.LPCWSTR]
    get_module.restype = wintypes.HMODULE
    if "OpenGL.platform" in sys.modules or get_module("opengl32.dll"):
        raise RuntimeError("Software OpenGL requires a fresh renderer process.")

    with _verified_driver(cache_root) as alias:
        # The absolute DLL's imports are all Windows system components. Never
        # add the private alias directory to PATH or the global DLL search path.
        library = ctypes.WinDLL(str(alias), winmode=0x00000800)
        if get_module("opengl32.dll") != library._handle:
            raise RuntimeError("Software OpenGL could not be selected for Cubism.")
        from OpenGL.plugins import PlatformPlugin

        _driver = library
        PlatformPlugin(_PLATFORM, __name__ + ".software_platform")
        os.environ.update(QT_OPENGL="software", QT_OPENGL_DLL=str(alias),
                          PYOPENGL_PLATFORM=_PLATFORM)
        # Graphics objects can survive until interpreter shutdown. Their driver
        # and platform selection live for the whole child process.
        yield
