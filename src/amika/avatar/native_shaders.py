"""Pinned copies of explicitly selected, unchanged official Cubism shaders.

The GLSL is third-party Live2D Open Software, retained only in selected ignored
development storage. This Python loader does not author, rewrite, compile, or
execute shader source; imports never search for SDK assets or initialize OpenGL.
"""

from contextlib import contextmanager, ExitStack
import hashlib
import os
from pathlib import Path
import stat
from types import MappingProxyType

from .model import ModelValidationError
from .physics import _pin_cache
from .snapshot import _read_pin


SHADER_PROFILE = "cubism-native-sdk-5-r.5-standard-glsl120"
MAX_SHADER_BYTES = 64 * 1024
SHADER_SHA256 = MappingProxyType({
    "VertShaderSrc.vert": "31224999977586c5e4054a2276df5e30c7062ce276c22981c0da8b0a5d50ecde",
    "VertShaderSrcMasked.vert": "e68ff07c63a6fde693da8acf5eea27094cce29cf2afa448b251602fd3a6324b2",
    "VertShaderSrcSetupMask.vert": "24f566347bd2f1e17ef9e5a96ba3870ff4bfd4fb8d3caf5586a1dab2ae372e0a",
    "FragShaderSrc.frag": "a05759315a2471adad530e58e0a7ced243b87bb25250fb522a188cfd9f6f4c65",
    "FragShaderSrcMask.frag": "eded9e550c7c59c3afbb7e35b3f0b2323f01531cac5f0c3b4a28375827cc91d8",
    "FragShaderSrcMaskInverted.frag": "50e07d507b4147b1b96619e1fdf4a7415ace37c6cd8e47c55b5f6fe5ae1c99ed",
    "FragShaderSrcSetupMask.frag": "e93547427c052a54f36c3e668cebf443313d996686a00077dbef08d733617574",
})
SHADER_NAMES = tuple(SHADER_SHA256)
PROGRAM_FILES = MappingProxyType({
    "normal": ("VertShaderSrc.vert", "FragShaderSrc.frag"),
    "masked": ("VertShaderSrcMasked.vert", "FragShaderSrcMask.frag"),
    "inverted": ("VertShaderSrcMasked.vert", "FragShaderSrcMaskInverted.frag"),
    "setup_mask": ("VertShaderSrcSetupMask.vert", "FragShaderSrcSetupMask.frag"),
})
_CODES = frozenset({"invalid_shader_selection", "unsafe_shader_path", "shader_unavailable",
                    "shader_limit", "shader_changed", "shader_hash_mismatch",
                    "invalid_shader_source"})


class NativeShaderError(ValueError):
    """A bounded admission code; never retain selected paths or shader contents."""

    def __init__(self, code):
        self.code = code if code in _CODES else "invalid_shader_selection"
        super().__init__(self.code)


def _selection(directory):
    if not isinstance(directory, (str, Path)):
        raise NativeShaderError("invalid_shader_selection")
    try:
        encoded = str(directory).encode("utf-8")
    except UnicodeError:
        raise NativeShaderError("invalid_shader_selection") from None
    if not encoded or len(encoded) > 32768 or "\0" in str(directory):
        raise NativeShaderError("invalid_shader_selection")
    selected = Path(directory)
    local_root = _local_root()
    if (not selected.is_absolute() or ".." in selected.parts
            or selected == local_root or not selected.is_relative_to(local_root)):
        raise NativeShaderError("unsafe_shader_path")
    try:
        if selected.resolve(strict=True) != selected:
            raise NativeShaderError("unsafe_shader_path")
        if not selected.is_dir():
            raise NativeShaderError("unsafe_shader_path")
    except RuntimeError:
        raise NativeShaderError("unsafe_shader_path") from None
    except OSError:
        raise NativeShaderError("shader_unavailable") from None
    return selected


def _local_root():
    """Use only the existing strict source/frozen repository diagnostic layout."""
    from .crash_fixture import FixtureError, _repository
    try:
        return _repository() / ".local"
    except (FixtureError, OSError, RuntimeError):
        raise NativeShaderError("unsafe_shader_path") from None


def _identity(info):
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


@contextmanager
def pin_shaders(selected_directory):
    """Yield immutable shader text while retaining file and ancestry pins.

    Every filename and hash belongs to one reviewed SDK profile. No replacement
    manifest, fallback location, environment search, or source transformation is
    accepted. Use in an owned preparation/native worker, not an interactive slot.
    """
    selected = _selection(selected_directory)
    yielded = False
    try:
        with ExitStack() as pins:
            pins.enter_context(_pin_cache(selected))
            if selected.resolve(strict=True) != selected:
                raise NativeShaderError("unsafe_shader_path")
            sources = {}
            for name, expected in SHADER_SHA256.items():
                stream = pins.enter_context(_read_pin(selected / name, snapshot_file=True))
                before = os.fstat(stream.fileno())
                if not stat.S_ISREG(before.st_mode) or not 1 <= before.st_size <= MAX_SHADER_BYTES:
                    raise NativeShaderError("shader_limit")
                data = stream.read(MAX_SHADER_BYTES + 1)
                if (len(data) != before.st_size
                        or _identity(before) != _identity(os.fstat(stream.fileno()))):
                    raise NativeShaderError("shader_changed")
                if hashlib.sha256(data).hexdigest() != expected:
                    raise NativeShaderError("shader_hash_mismatch")
                try:
                    source = data.decode("utf-8")
                except UnicodeError:
                    raise NativeShaderError("invalid_shader_source") from None
                if "\0" in source:
                    raise NativeShaderError("invalid_shader_source")
                sources[name] = source
            yielded = True
            yield MappingProxyType(sources)
    except NativeShaderError:
        raise
    except ModelValidationError:
        if yielded:
            raise
        raise NativeShaderError("unsafe_shader_path") from None
    except OSError:
        if yielded:
            raise
        raise NativeShaderError("shader_unavailable") from None


def load_shaders(selected_directory):
    """Return immutable verified text copies; no native handles escape."""
    with pin_shaders(selected_directory) as sources:
        return sources
