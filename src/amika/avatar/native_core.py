"""Python ownership for the reviewed Cubism Native SDK 5-r.5 Core C API.

All bound declarations were compared with the exact official
Core/include/Live2DCubismCore.h identified by VERIFIED_HEADER_SHA256. The header
confirms two consistency arguments and writable parameter/part buffers. It also
defines unsigned MOC versions through 6 and byte-sized offscreen flags; the
latter getter is outside this bridge's supported rendering subset.

Combined drawable/offscreen render-order semantics additionally follow pages
44-45 of https://cubism.live2d.com/sdk-doc/reference/NativeCoreAPIReference_en_r15.pdf.
Native execution, full rendering parity, and redistribution acceptance remain
separate evidence. Importing this module never loads a Cubism library.
"""

from dataclasses import dataclass, field
import ctypes
from enum import IntEnum, IntFlag
import math
from pathlib import Path
import sys
import threading
from types import MappingProxyType
from typing import Mapping

import numpy as np

from .native_virtual import VirtualState, VirtualValueError


class NativeCoreError(RuntimeError):
    """A Core contract, ownership, or admission check failed."""

    def __init__(self, message: str, *, code: str = "core_contract"):
        super().__init__(message)
        self.code = code


ABI_PROFILE = "cubism-native-sdk-5-r.5-core-6.0.1"
VERIFIED_HEADER_SHA256: str | None = (
    "6f1802780d1eb36ff39705e0764f9eeed9b41c313a13ac155270c6f4ad51d53f"
)
# SDK 5-r.5's acquired Core changelog pins 06.00.0001. Editor/model format
# versions are separate from this packed Core version.
SUPPORTED_CORE_VERSIONS = (0x0600_0001,)
MOC_ALIGNMENT = 64
MODEL_ALIGNMENT = 16
DRAWABLE_VISIBLE_FLAG = 1 << 0
# Pinned Core 6.0.1 multi-parameter interpolation was observed up to six
# float32 ULP above unity. This is a copied-snapshot guard, not an SDK promise.
DRAWABLE_OPACITY_TOLERANCE = 8 * 2**-23


class DrawableFlags(IntFlag):
    BLEND_ADDITIVE = 1 << 0
    BLEND_MULTIPLICATIVE = 1 << 1
    DOUBLE_SIDED = 1 << 2
    INVERTED_MASK = 1 << 3


class DynamicDrawableFlags(IntFlag):
    VISIBLE = 1 << 0
    VISIBILITY_CHANGED = 1 << 1
    OPACITY_CHANGED = 1 << 2
    DRAW_ORDER_CHANGED = 1 << 3
    RENDER_ORDER_CHANGED = 1 << 4
    VERTEX_POSITIONS_CHANGED = 1 << 5
    BLEND_COLOR_CHANGED = 1 << 6


class ColorBlendType(IntEnum):
    NORMAL = 0
    ADD_COMPATIBLE = 1
    MULTIPLY_COMPATIBLE = 2
    ADD = 3
    ADD_GLOW = 4
    DARKEN = 5
    MULTIPLY = 6
    COLOR_BURN = 7
    LINEAR_BURN = 8
    LIGHTEN = 9
    SCREEN = 10
    COLOR_DODGE = 11
    OVERLAY = 12
    SOFT_LIGHT = 13
    HARD_LIGHT = 14
    LINEAR_LIGHT = 15
    HUE = 16
    COLOR = 17


class AlphaBlendType(IntEnum):
    OVER = 0
    ATOP = 1
    OUT = 2
    CONJOINT_OVER = 3
    DISJOINT_OVER = 4


@dataclass(frozen=True)
class CoreLimits:
    max_moc_bytes: int = 64 * 1024 * 1024
    max_model_bytes: int = 256 * 1024 * 1024
    max_parameters: int = 16_384
    max_parts: int = 16_384
    max_drawables: int = 4_096
    max_offscreens: int = 4_096
    max_vertices_per_drawable: int = 65_536
    max_indices_per_drawable: int = 1_048_576
    max_total_vertices: int = 1_048_576
    max_total_indices: int = 4_194_304
    max_total_masks: int = 65_536
    max_id_bytes: int = 256

    def __post_init__(self):
        for name, value in vars(self).items():
            if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
                raise ValueError(f"{name} must be a positive integer.")
        if self.max_vertices_per_drawable > 65_536:
            raise ValueError("Core drawable indices are unsigned 16-bit values.")
        if max(self.max_moc_bytes, self.max_model_bytes) > 0xFFFF_FFFF:
            raise ValueError("Core buffer sizes must fit unsigned 32-bit values.")


@dataclass(frozen=True)
class ParameterInfo:
    id: str
    index: int
    minimum: float
    maximum: float
    default: float


@dataclass(frozen=True)
class PartInfo:
    id: str
    index: int
    parent_part_index: int = -1


@dataclass(frozen=True)
class CanvasInfo:
    size: tuple[float, float]
    origin: tuple[float, float]
    pixels_per_unit: float


@dataclass(frozen=True)
class DrawableSnapshot:
    index: int
    id: str
    texture_index: int
    constant_flags: int
    dynamic_flags: int
    opacity: float
    render_order: int
    vertices: tuple[tuple[float, float], ...]
    uvs: tuple[tuple[float, float], ...]
    indices: tuple[int, ...]
    masks: tuple[int, ...]
    blend_mode: int = 0
    multiply_color: tuple[float, float, float, float] = (1.0, 1.0, 1.0, 1.0)
    screen_color: tuple[float, float, float, float] = (0.0, 0.0, 0.0, 1.0)
    parent_part_index: int = -1
    _admission: object = field(default=None, init=False, repr=False, compare=False)

    @property
    def visible(self) -> bool:
        return bool(self.dynamic_flags & DRAWABLE_VISIBLE_FLAG)

    @property
    def color_blend_type(self) -> int:
        return self.blend_mode & 0xFF

    @property
    def alpha_blend_type(self) -> int:
        return (self.blend_mode >> 8) & 0xFF


@dataclass(frozen=True)
class BufferedDrawableSnapshot:
    """Admitted native frame data with accurate geometry decoded on request.

    The native renderer consumes counts and immutable buffers directly. Debug
    and compatibility reads return detached tuples without retaining a native
    pointer or a mutable cached view. This DTO does not claim native provenance
    merely by being constructed; only a fully admitted Core frame receives it.
    """

    index: int
    id: str
    texture_index: int
    constant_flags: int
    dynamic_flags: int
    opacity: float
    render_order: int
    vertex_count: int
    index_count: int
    masks: tuple[int, ...]
    buffers: tuple[bytes, bytes, bytes, bytes] = field(repr=False)
    blend_mode: int = 0
    multiply_color: tuple[float, float, float, float] = (1.0, 1.0, 1.0, 1.0)
    screen_color: tuple[float, float, float, float] = (0.0, 0.0, 0.0, 1.0)
    parent_part_index: int = -1
    _admission: object = field(default=None, init=False, repr=False, compare=False)

    @property
    def vertices(self) -> tuple[tuple[float, float], ...]:
        return tuple(np.frombuffer(self.buffers[0], dtype=_PACKED_VECTOR2_DTYPE,
                                   count=self.vertex_count).tolist())

    @property
    def uvs(self) -> tuple[tuple[float, float], ...]:
        return tuple(np.frombuffer(self.buffers[1], dtype=_PACKED_VECTOR2_DTYPE,
                                   count=self.vertex_count).tolist())

    @property
    def indices(self) -> tuple[int, ...]:
        return tuple(np.frombuffer(self.buffers[2], dtype=_PACKED_INDEX_DTYPE,
                                   count=self.index_count).tolist())

    @property
    def visible(self) -> bool:
        return bool(self.dynamic_flags & DRAWABLE_VISIBLE_FLAG)

    @property
    def color_blend_type(self) -> int:
        return self.blend_mode & 0xFF

    @property
    def alpha_blend_type(self) -> int:
        return (self.blend_mode >> 8) & 0xFF


_NATIVE_COPY_TOKEN = object()
_NATIVE_COPY_FIELDS = (
    "index", "id", "texture_index", "constant_flags", "dynamic_flags", "opacity",
    "render_order", "vertices", "uvs", "indices", "masks", "blend_mode",
    "multiply_color", "screen_color", "parent_part_index",
)
_BUFFERED_NATIVE_COPY_TOKEN = object()
_BUFFERED_NATIVE_COPY_FIELDS = (
    "index", "id", "texture_index", "constant_flags", "dynamic_flags", "opacity",
    "render_order", "vertex_count", "index_count", "masks", "buffers", "blend_mode",
    "multiply_color", "screen_color", "parent_part_index",
)


def is_native_drawable_copy(value):
    """Recognize an unchanged local copy; foreign/serialized DTOs carry no proof.

    This developer-only optimization capability records every original scalar
    and immutable container after full native snapshot admission. A replaced,
    deep-copied, or deliberately mutated object takes ordinary GL admission.
    It grants no wire trust and does not disable GL bounds or order checks.
    """
    if type(value) is DrawableSnapshot:
        token, fields = _NATIVE_COPY_TOKEN, _NATIVE_COPY_FIELDS
    elif type(value) is BufferedDrawableSnapshot:
        token, fields = _BUFFERED_NATIVE_COPY_TOKEN, _BUFFERED_NATIVE_COPY_FIELDS
    else:
        return False
    stored = vars(value)
    proof = stored.get("_admission")
    if (type(proof) is not tuple or len(proof) != 3 or proof[0] is not token
            or type(proof[1]) is not tuple or len(proof[1]) != len(fields)
            or type(proof[2]) is not tuple or len(proof[2]) != 4
            or any(type(buffer) is not bytes for buffer in proof[2])):
        return False
    for name, original in zip(fields, proof[1]):
        if name not in stored:
            return False
        current = stored[name]
        if type(original) is tuple:
            if current is not original:
                return False
        elif type(current) is not type(original) or current != original:
            return False
    if type(value) is BufferedDrawableSnapshot and proof[2] is not stored["buffers"]:
        return False
    return True


def native_drawable_buffers(value):
    """Return admitted detached XY/UV f32LE, index u16LE and mask i32LE bytes.

    These tightly packed immutable buffers never retain a native allocation.
    The renderer still validates lengths, contents and its own geometry limits.
    """
    return value._admission[2] if is_native_drawable_copy(value) else None


def native_drawable_layout(value):
    """Return admitted counts, eager masks and buffers without decoding geometry."""
    if not is_native_drawable_copy(value):
        return None
    if type(value) is BufferedDrawableSnapshot:
        return value.vertex_count, value.index_count, value.masks, value.buffers
    return len(value.vertices), len(value.indices), value.masks, value._admission[2]


class _AlignedBuffer:
    """Keep the original allocation alive alongside its aligned usable region."""

    def __init__(self, size: int, alignment: int, maximum: int):
        if isinstance(size, bool) or not isinstance(size, int) or not 0 < size <= maximum:
            raise NativeCoreError("Core buffer size is outside the allowed bounds.")
        if (isinstance(alignment, bool) or not isinstance(alignment, int)
                or alignment <= 0 or alignment & (alignment - 1)):
            raise NativeCoreError("Core alignment must be a positive power of two.")
        self.size = size
        self._allocation = ctypes.create_string_buffer(size + alignment - 1)
        raw_address = ctypes.addressof(self._allocation)
        self.address = (raw_address + alignment - 1) & -alignment

    @property
    def pointer(self):
        return ctypes.c_void_p(self.address)

    def contains(self, address: int, size: int) -> bool:
        return size >= 0 and self.address <= address <= self.address + self.size - size

    def copy_from(self, data: bytes):
        if len(data) != self.size:
            raise NativeCoreError("MOC snapshot size does not match its owned buffer.")
        ctypes.memmove(self.address, data, self.size)


def _finite(value, label: str) -> float:
    value = float(value)
    if not math.isfinite(value):
        raise NativeCoreError(f"{label} must be finite.")
    return value


class _CsmMoc(ctypes.Structure):
    pass


class _CsmModel(ctypes.Structure):
    pass


class _CsmVector2(ctypes.Structure):
    _fields_ = [("X", ctypes.c_float), ("Y", ctypes.c_float)]


class _CsmVector4(ctypes.Structure):
    _fields_ = [("X", ctypes.c_float), ("Y", ctypes.c_float),
                ("Z", ctypes.c_float), ("W", ctypes.c_float)]


_VECTOR2_DTYPE = np.dtype(_CsmVector2)
_VECTOR4_DTYPE = np.dtype(_CsmVector4)
_FLOAT_DTYPE = np.dtype(ctypes.c_float)
_FLAG_DTYPE = np.dtype(ctypes.c_ubyte)
_INDEX_DTYPE = np.dtype(ctypes.c_ushort)
_MASK_DTYPE = np.dtype(ctypes.c_int)
_PACKED_VECTOR2_DTYPE = np.dtype([("X", "<f4"), ("Y", "<f4")])
_PACKED_INDEX_DTYPE = np.dtype("<u2")
_PACKED_MASK_DTYPE = np.dtype("<i4")
_POINTER_DTYPE = np.dtype(np.uintp)


def _copy_vectors(values, label, *, with_bytes=False):
    """Validate guarded native vectors in bulk, then detach exact float tuples."""
    if len(values) == 0:
        return ((), b"") if with_bytes else ()
    vectors = np.frombuffer(values, dtype=_VECTOR2_DTYPE, count=len(values))
    finite = np.isfinite(vectors["X"]) & np.isfinite(vectors["Y"])
    if not finite.all():
        index = int(np.flatnonzero(~finite)[0])
        # Preserve the first bad row/component's scalar admission error.
        _finite(vectors["X"][index], label + " X")
        _finite(vectors["Y"][index], label + " Y")
    copied = tuple(vectors.tolist())
    if with_bytes:
        return copied, vectors.astype(_PACKED_VECTOR2_DTYPE, copy=False).tobytes()
    return copied


def _copy_references(values, maximum, message, *, signed=False, with_bytes=False):
    """Check every current native reference before returning detached ints."""
    if len(values) == 0:
        return ((), b"") if with_bytes else ()
    dtype = _MASK_DTYPE if signed else _INDEX_DTYPE
    references = np.frombuffer(values, dtype=dtype, count=len(values))
    if np.any(references >= maximum) or signed and np.any(references < 0):
        raise NativeCoreError(message)
    copied = tuple(references.tolist())
    if with_bytes:
        packed = _PACKED_MASK_DTYPE if signed else _PACKED_INDEX_DTYPE
        return copied, references.astype(packed, copy=False).tobytes()
    return copied


def _canonical_buffers(buffers, counts, values, dtype):
    """Keep already canonical copies, otherwise convert and split by count."""
    if values.dtype == dtype:
        return buffers
    packed = values.astype(dtype, copy=False).tobytes()
    result = []
    offset = 0
    for count in counts:
        end = offset + count * dtype.itemsize
        result.append(packed[offset:end])
        offset = end
    return tuple(result)


def _reuse_copied_sequences(buffers, dtype, previous):
    """Convert changed, revalidated bytes together; reuse equal immutable data."""
    reusable = len(previous) == len(buffers)
    changed = [index for index, buffer in enumerate(buffers)
               if not reusable or buffer != previous[index][1]]
    sequences = [entry[0] for entry in previous] if reusable else [None] * len(buffers)
    if changed:
        values = np.frombuffer(b"".join(buffers[index] for index in changed), dtype=dtype).tolist()
        offset = 0
        for index in changed:
            end = offset + len(buffers[index]) // dtype.itemsize
            sequences[index] = tuple(values[offset:end])
            offset = end
    return tuple(sequences), tuple(zip(sequences, buffers))


def _copy_drawable_state(arrays, part_count):
    """Validate detached copies of already guarded scalar/color arrays in bulk."""
    flags, dynamic, modes, multiply, screen, parents, textures, opacities = (
        np.frombuffer(bytes(values), dtype=dtype) for values, dtype in zip(arrays,
            (_FLAG_DTYPE, _FLAG_DTYPE, _MASK_DTYPE, _VECTOR4_DTYPE, _VECTOR4_DTYPE,
             _MASK_DTYPE, _MASK_DTYPE, _FLOAT_DTYPE)))
    finite = np.isfinite(opacities)
    if not finite.all():
        _finite(opacities[int(np.flatnonzero(~finite)[0])], "Drawable opacity")
    outside = ((opacities < -DRAWABLE_OPACITY_TOLERANCE)
               | (opacities > 1.0 + DRAWABLE_OPACITY_TOLERANCE))
    if outside.any():
        raise NativeCoreError("Core drawable opacity must be between zero and one.")
    if np.any(textures < 0):
        raise NativeCoreError("Core drawable texture indices must be non-negative.")
    # Both header enums are contiguous from zero; retain _blend_mode for the
    # first bad encoding's exact error code and distinction from high bits.
    invalid_modes = ((modes < 0) | (modes > 0xFFFF)
                     | ((modes & 0xFF) > int(ColorBlendType.COLOR))
                     | (((modes >> 8) & 0xFF) > int(AlphaBlendType.DISJOINT_OVER)))
    if invalid_modes.any():
        _blend_mode(modes[int(np.flatnonzero(invalid_modes)[0])])
    for colors, label in ((multiply, "Multiply color"), (screen, "Screen color")):
        finite = np.ones(len(colors), dtype=bool)
        for component in ("X", "Y", "Z", "W"):
            finite &= np.isfinite(colors[component])
        if not finite.all():
            index = int(np.flatnonzero(~finite)[0])
            for component in ("X", "Y", "Z", "W"):
                _finite(colors[component][index], label)
    invalid_parents = (parents < -1) | (parents >= part_count)
    if invalid_parents.any():
        _parent_index(parents[int(np.flatnonzero(invalid_parents)[0])], part_count)
    # The existing scalar normalization chooses positive zero even for -0.0.
    # Explicit comparisons preserve that tie behavior without touching Core.
    normalized = opacities.copy()
    normalized[opacities <= 0.0] = 0.0
    normalized[opacities >= 1.0] = 1.0
    return tuple(tuple(values.tolist()) for values in
                 (flags, dynamic, modes, multiply, screen, parents, textures, normalized))


_MOC = ctypes.POINTER(_CsmMoc)
_MODEL = ctypes.POINTER(_CsmModel)
_FLOATS = ctypes.POINTER(ctypes.c_float)
_INTS = ctypes.POINTER(ctypes.c_int)
_FLAGS = ctypes.POINTER(ctypes.c_ubyte)
_VECTORS = ctypes.POINTER(_CsmVector2)
_COLORS = ctypes.POINTER(_CsmVector4)
_USHORTS = ctypes.POINTER(ctypes.c_ushort)
_IDS = ctypes.POINTER(ctypes.c_char_p)

# Exact SDK header declarations; ctypes does not express C const qualifiers.
# Opaque Core structures are never inspected, and no private layout is read.
_SIGNATURES = {
    "csmGetVersion": (ctypes.c_uint, ()),
    "csmGetLatestMocVersion": (ctypes.c_uint, ()),
    "csmGetMocVersion": (ctypes.c_uint, (ctypes.c_void_p, ctypes.c_uint)),
    "csmHasMocConsistency": (ctypes.c_int, (ctypes.c_void_p, ctypes.c_uint)),
    "csmReviveMocInPlace": (_MOC, (ctypes.c_void_p, ctypes.c_uint)),
    "csmGetSizeofModel": (ctypes.c_uint, (_MOC,)),
    "csmInitializeModelInPlace": (_MODEL, (_MOC, ctypes.c_void_p, ctypes.c_uint)),
    "csmUpdateModel": (None, (_MODEL,)),
    "csmReadCanvasInfo": (None, (_MODEL, _VECTORS, _VECTORS, _FLOATS)),
    "csmGetParameterCount": (ctypes.c_int, (_MODEL,)),
    "csmGetParameterIds": (_IDS, (_MODEL,)),
    "csmGetParameterMinimumValues": (_FLOATS, (_MODEL,)),
    "csmGetParameterMaximumValues": (_FLOATS, (_MODEL,)),
    "csmGetParameterDefaultValues": (_FLOATS, (_MODEL,)),
    "csmGetParameterValues": (_FLOATS, (_MODEL,)),
    "csmGetPartCount": (ctypes.c_int, (_MODEL,)),
    "csmGetPartIds": (_IDS, (_MODEL,)),
    "csmGetPartOpacities": (_FLOATS, (_MODEL,)),
    "csmGetPartParentPartIndices": (_INTS, (_MODEL,)),
    "csmGetDrawableCount": (ctypes.c_int, (_MODEL,)),
    "csmGetDrawableIds": (_IDS, (_MODEL,)),
    "csmGetDrawableConstantFlags": (_FLAGS, (_MODEL,)),
    "csmGetDrawableDynamicFlags": (_FLAGS, (_MODEL,)),
    "csmGetDrawableBlendModes": (_INTS, (_MODEL,)),
    "csmGetDrawableMultiplyColors": (_COLORS, (_MODEL,)),
    "csmGetDrawableScreenColors": (_COLORS, (_MODEL,)),
    "csmGetDrawableParentPartIndices": (_INTS, (_MODEL,)),
    "csmGetDrawableTextureIndices": (_INTS, (_MODEL,)),
    "csmGetOffscreenCount": (ctypes.c_int, (_MODEL,)),
    "csmGetRenderOrders": (_INTS, (_MODEL,)),
    "csmGetDrawableOpacities": (_FLOATS, (_MODEL,)),
    "csmGetDrawableMaskCounts": (_INTS, (_MODEL,)),
    "csmGetDrawableMasks": (ctypes.POINTER(_INTS), (_MODEL,)),
    "csmGetDrawableVertexCounts": (_INTS, (_MODEL,)),
    "csmGetDrawableVertexPositions": (ctypes.POINTER(_VECTORS), (_MODEL,)),
    "csmGetDrawableVertexUvs": (ctypes.POINTER(_VECTORS), (_MODEL,)),
    "csmGetDrawableIndexCounts": (_INTS, (_MODEL,)),
    "csmGetDrawableIndices": (ctypes.POINTER(_USHORTS), (_MODEL,)),
    "csmResetDrawableDynamicFlags": (None, (_MODEL,)),
}
REQUIRED_EXPORTS = tuple(_SIGNATURES)


def _address(pointer) -> int:
    return ctypes.cast(pointer, ctypes.c_void_p).value or 0


def _count(value, maximum: int, label: str) -> int:
    value = int(value)
    if not 0 <= value <= maximum:
        raise NativeCoreError(f"{label} count is outside the allowed bounds.")
    return value


def _parent_index(value: int, count: int) -> int:
    value = int(value)
    if not -1 <= value < count:
        raise NativeCoreError("Core parent part indices must be root or refer to an existing part.")
    return value


def _validate_part_tree(parents: tuple[int, ...]):
    """Validate arbitrary parent index order without recursive tree walking."""
    state = bytearray(len(parents))
    for index in range(len(parents)):
        if state[index] == 2:
            continue
        path = []
        current = index
        while current != -1 and state[current] == 0:
            state[current] = 1
            path.append(current)
            current = parents[current]
        if current != -1 and state[current] == 1:
            raise NativeCoreError("Core part hierarchy must not contain a cycle.")
        for visited in path:
            state[visited] = 2


def _blend_mode(value: int) -> int:
    value = int(value)
    if not 0 <= value <= 0xFFFF:
        raise NativeCoreError("Core blend mode has undocumented high bits.",
                              code="unsupported_blend_mode")
    try:
        ColorBlendType(value & 0xFF)
        AlphaBlendType((value >> 8) & 0xFF)
    except ValueError as error:
        raise NativeCoreError("Core blend mode has an undocumented color or alpha type.",
                              code="unsupported_blend_mode") from error
    return value


def _color(value: _CsmVector4, label: str) -> tuple[float, float, float, float]:
    # The getter contract defines float components but no numeric unit range.
    # W is currently unused; copy it without treating it as an alpha multiplier.
    return tuple(_finite(component, label) for component in
                 (value.X, value.Y, value.Z, value.W))


class NativeCore:
    """An admitted DLL, or a deterministic Python implementation of its C API."""

    @classmethod
    def from_dll(cls, selected_path: str | Path, *, limits: CoreLimits | None = None):
        selected_path = Path(selected_path)
        if not selected_path.is_absolute() or selected_path.suffix.lower() != ".dll":
            raise NativeCoreError("Select one absolute DLL path.", code="invalid_dll_path")
        try:
            selected_path = selected_path.resolve(strict=True)
        except (OSError, RuntimeError) as error:
            raise NativeCoreError("The selected Core DLL is unavailable.",
                                  code="invalid_dll_path") from error
        if not selected_path.is_file() or selected_path.suffix.lower() != ".dll":
            raise NativeCoreError("The selected Core DLL is not a DLL file.",
                                  code="invalid_dll_path")
        if VERIFIED_HEADER_SHA256 is None:
            raise NativeCoreError(
                "The exact official Core header has not been verified; DLL loading is disabled.",
                code="header_unverified")
        if sys.platform != "win32" or ctypes.sizeof(ctypes.c_void_p) != 8:
            raise NativeCoreError("Core loading requires Windows x64.", code="unsupported_platform")
        try:
            # x64 uses the Windows x64 ABI. The selected file is absolute;
            # dependencies may resolve only from System32, never cwd or PATH.
            library = ctypes.CDLL(str(selected_path), winmode=0x0000_0800)
        except OSError as error:
            raise NativeCoreError("The selected Core DLL could not be loaded.",
                                  code="dll_load_failed") from error
        instance = cls()
        instance._initialize(library, limits or CoreLimits())
        return instance

    @classmethod
    def from_library(cls, fixture_library, *, limits: CoreLimits | None = None):
        """Bind a Python fake for deterministic tests without loading a DLL."""
        if (isinstance(fixture_library, ctypes.CDLL)
                or any(isinstance(getattr(fixture_library, name, None), ctypes._CFuncPtr)
                       for name in REQUIRED_EXPORTS)):
            raise NativeCoreError("Real libraries require verified DLL admission.",
                                  code="header_unverified")
        instance = cls()
        instance._initialize(fixture_library, limits or CoreLimits())
        return instance

    def _initialize(self, library, limits: CoreLimits):
        missing = [name for name in REQUIRED_EXPORTS if not callable(getattr(library, name, None))]
        if missing:
            raise NativeCoreError("The Core library lacks required public exports: "
                                  + ", ".join(missing), code="missing_export")
        for name, (result_type, argument_types) in _SIGNATURES.items():
            function = getattr(library, name)
            function.restype = result_type
            function.argtypes = list(argument_types)
        self._library = library
        self.limits = limits
        self.version = int(library.csmGetVersion())
        if self.version not in SUPPORTED_CORE_VERSIONS:
            raise NativeCoreError("The Core version does not match the reviewed ABI profile.",
                                  code="unsupported_core_version")

    @property
    def version_string(self) -> str:
        return f"{self.version >> 24}.{(self.version >> 16) & 0xFF}.{self.version & 0xFFFF}"

    def create_model(self, moc_bytes: bytes):
        return NativeCoreModel(self, moc_bytes)


class NativeCoreModel:
    """One owned MOC/model pair confined to its creating thread.

    Getters produce copied immutable snapshots. No borrowed native pointer
    escapes this interface. Real probes still require a child process: neither
    pointer guards nor Python exception handling can contain a native fault.
    """

    def __init__(self, core: NativeCore, moc_bytes: bytes):
        self._owner_thread = threading.current_thread()
        self._closed = False
        self._evaluated = False
        self._generation = 0
        self._geometry_copy_cache = ((), (), (), ())
        self._core = core
        self._library = core._library
        self._moc_buffer = None
        self._model_buffer = None
        self._moc = None
        self._model = None
        self._virtual = None
        limits = core.limits
        if (not isinstance(moc_bytes, bytes) or len(moc_bytes) < 4
                or len(moc_bytes) > limits.max_moc_bytes or moc_bytes[:4] != b"MOC3"):
            raise NativeCoreError("Provide a bounded immutable MOC3 snapshot.", code="invalid_moc")
        try:
            self._moc_buffer = _AlignedBuffer(len(moc_bytes), MOC_ALIGNMENT, limits.max_moc_bytes)
            self._moc_buffer.copy_from(moc_bytes)
            file_version = int(self._library.csmGetMocVersion(self._moc_buffer.pointer,
                                                            len(moc_bytes)))
            latest_version = int(self._library.csmGetLatestMocVersion())
            if not 0 < file_version <= latest_version:
                raise NativeCoreError("The MOC format is not supported by this Core.",
                                      code="unsupported_moc_version")
            self.moc_version = file_version
            if self._library.csmHasMocConsistency(self._moc_buffer.pointer, len(moc_bytes)) != 1:
                raise NativeCoreError("Core rejected the MOC consistency check.", code="invalid_moc")
            moc_address = _address(self._library.csmReviveMocInPlace(self._moc_buffer.pointer,
                                                                   len(moc_bytes)))
            if not moc_address or not self._moc_buffer.contains(moc_address, 1):
                raise NativeCoreError("Core returned an invalid owned MOC address.")
            self._moc = ctypes.cast(moc_address, _MOC)
            size = int(self._library.csmGetSizeofModel(self._moc))
            self._model_buffer = _AlignedBuffer(size, MODEL_ALIGNMENT, limits.max_model_bytes)
            model_address = _address(self._library.csmInitializeModelInPlace(
                self._moc, self._model_buffer.pointer, size))
            if not model_address or not self._model_buffer.contains(model_address, 1):
                raise NativeCoreError("Core returned an invalid owned model address.")
            self._model = ctypes.cast(model_address, _MODEL)
            self._read_catalogues()
            self._read_canvas()
        except BaseException:
            self.close()
            raise

    def _ensure_open(self):
        if threading.current_thread() is not self._owner_thread:
            raise NativeCoreError("The Core model belongs to another thread.", code="wrong_thread")
        if self._closed:
            raise NativeCoreError("The Core model is closed.", code="model_closed")

    def _owned_span(self, address: int, size: int):
        for buffer in (self._model_buffer, self._moc_buffer):
            if buffer is not None and buffer.contains(address, size):
                return buffer
        raise NativeCoreError("Core returned a pointer outside its owned MOC/model buffers.")

    def _array(self, pointer, item_type, count: int):
        self._ensure_open()
        if count == 0:
            return ()
        address = _address(pointer)
        if not address:
            raise NativeCoreError("Core returned a null pointer for a nonempty array.")
        if address % ctypes.alignment(item_type):
            raise NativeCoreError("Core returned an incorrectly aligned array pointer.")
        owner = self._owned_span(address, ctypes.sizeof(item_type) * count)
        values = (item_type * count).from_address(address)
        self._ensure_open()
        del owner
        return values

    def _ids(self, pointer, count: int) -> tuple[str, ...]:
        # c_char_p indexing reads an unbounded NUL-terminated string. Read the
        # pointer values as void* instead, then scan only the bounded owned span.
        # The header calls IDs ANSI strings. This bridge admits UTF-8 IDs for
        # comparison with validated JSON data and rejects other narrow encodings.
        addresses = self._array(pointer, ctypes.c_void_p, count)
        ids = []
        for address in addresses:
            if not address:
                raise NativeCoreError("Core returned a null ID pointer.")
            buffer = self._owned_span(address, 1)
            available = buffer.address + buffer.size - address
            raw = ctypes.string_at(address, min(available, self._core.limits.max_id_bytes + 1))
            end = raw.find(b"\0")
            if end <= 0 or end > self._core.limits.max_id_bytes:
                raise NativeCoreError("Core ID is empty, unterminated, or too long.")
            try:
                value = raw[:end].decode("utf-8")
            except UnicodeDecodeError as error:
                raise NativeCoreError("Core ID is not valid UTF-8.") from error
            if value in ids:
                raise NativeCoreError("Core IDs must be unique within their catalogue.")
            ids.append(value)
        return tuple(ids)

    def _read_catalogues(self):
        limits = self._core.limits
        lib = self._library
        pointer = self._model
        parameter_count = _count(lib.csmGetParameterCount(pointer), limits.max_parameters,
                                 "Parameter")
        ids = self._ids(lib.csmGetParameterIds(pointer), parameter_count)
        minimums = self._array(lib.csmGetParameterMinimumValues(pointer), ctypes.c_float,
                              parameter_count)
        maximums = self._array(lib.csmGetParameterMaximumValues(pointer), ctypes.c_float,
                              parameter_count)
        defaults = self._array(lib.csmGetParameterDefaultValues(pointer), ctypes.c_float,
                              parameter_count)
        parameters = []
        for index, id in enumerate(ids):
            minimum = _finite(minimums[index], "Parameter minimum")
            maximum = _finite(maximums[index], "Parameter maximum")
            default = _finite(defaults[index], "Parameter default")
            if not minimum <= default <= maximum:
                raise NativeCoreError("Core parameter default must lie within its limits.")
            parameters.append(ParameterInfo(id, index, minimum, maximum, default))
        self._parameters = tuple(parameters)
        self._parameter_catalogue = MappingProxyType({p.id: p for p in parameters})
        part_count = _count(lib.csmGetPartCount(pointer), limits.max_parts, "Part")
        part_ids = self._ids(lib.csmGetPartIds(pointer), part_count)
        parent_indices = self._array(lib.csmGetPartParentPartIndices(pointer), ctypes.c_int,
                                     part_count)
        parents = tuple(_parent_index(value, part_count) for value in parent_indices)
        _validate_part_tree(parents)
        self._parts = tuple(PartInfo(id, index, parents[index])
                            for index, id in enumerate(part_ids))
        self._part_catalogue = MappingProxyType({part.id: part for part in self._parts})
        self._drawable_count = _count(lib.csmGetDrawableCount(pointer), limits.max_drawables,
                                      "Drawable")
        self._drawable_ids = self._ids(lib.csmGetDrawableIds(pointer), self._drawable_count)
        self._offscreen_count = _count(lib.csmGetOffscreenCount(pointer), limits.max_offscreens,
                                       "Offscreen")
        self.parameter_values()
        self.part_opacities()

    def _read_canvas(self):
        size = _CsmVector2()
        origin = _CsmVector2()
        unit = ctypes.c_float()
        self._library.csmReadCanvasInfo(self._model, ctypes.byref(size), ctypes.byref(origin),
                                       ctypes.byref(unit))
        size_tuple = (_finite(size.X, "Canvas width"), _finite(size.Y, "Canvas height"))
        origin_tuple = (_finite(origin.X, "Canvas origin X"), _finite(origin.Y, "Canvas origin Y"))
        pixels_per_unit = _finite(unit.value, "Canvas pixels per unit")
        if min(size_tuple) <= 0 or pixels_per_unit <= 0:
            raise NativeCoreError("Canvas dimensions and pixels per unit must be positive.")
        self._canvas = CanvasInfo(size_tuple, origin_tuple, pixels_per_unit)

    @property
    def parameters(self) -> tuple[ParameterInfo, ...]:
        self._ensure_open()
        return self._parameters

    @property
    def parameter_catalogue(self) -> Mapping[str, ParameterInfo]:
        self._ensure_open()
        return self._parameter_catalogue

    @property
    def parts(self) -> tuple[PartInfo, ...]:
        self._ensure_open()
        return self._parts

    @property
    def canvas(self) -> CanvasInfo:
        self._ensure_open()
        return self._canvas

    @property
    def offscreen_count(self) -> int:
        self._ensure_open()
        return self._offscreen_count

    @property
    def generation(self) -> int:
        self._ensure_open()
        return self._generation

    def parameter_values(self) -> Mapping[str, float]:
        self._ensure_open()
        values = self._array(self._library.csmGetParameterValues(self._model), ctypes.c_float,
                             len(self._parameters))
        return MappingProxyType({parameter.id: _finite(values[parameter.index], "Parameter value")
                                 for parameter in self._parameters})

    def set_parameter(self, id: str, value: float) -> bool:
        self._ensure_open()
        parameter = self._parameter_catalogue.get(id)
        if parameter is None:
            return False
        value = _finite(value, "Parameter value")
        values = self._array(self._library.csmGetParameterValues(self._model), ctypes.c_float,
                             len(self._parameters))
        values[parameter.index] = min(parameter.maximum, max(parameter.minimum, value))
        self._evaluated = False
        return True

    def part_opacities(self) -> Mapping[str, float]:
        self._ensure_open()
        values = self._array(self._library.csmGetPartOpacities(self._model), ctypes.c_float,
                             len(self._parts))
        return MappingProxyType({part.id: _finite(values[part.index], "Part opacity")
                                 for part in self._parts})

    def set_part_opacity(self, id: str, value: float) -> bool:
        self._ensure_open()
        part = self._part_catalogue.get(id)
        if part is None:
            return False
        value = _finite(value, "Part opacity")
        values = self._array(self._library.csmGetPartOpacities(self._model), ctypes.c_float,
                             len(self._parts))
        values[part.index] = min(1.0, max(0.0, value))
        self._evaluated = False
        return True

    def set_frame_values(self, parameters: Mapping[str, float],
                         parts: Mapping[str, float]) -> bool:
        """Admit complete frame values before fetching or modifying native arrays."""
        self._ensure_open()
        if not isinstance(parameters, Mapping) or not isinstance(parts, Mapping):
            return False
        parameters, parts = dict(parameters), dict(parts)
        if (any(type(name) is not str for name in parameters)
                or any(type(name) is not str for name in parts)
                or parameters.keys() != self._parameter_catalogue.keys()
                or parts.keys() != self._part_catalogue.keys()):
            return False
        parameter_values = [min(parameter.maximum, max(parameter.minimum,
            _finite(parameters[parameter.id], "Parameter value")))
            for parameter in self._parameters]
        part_values = [min(1.0, max(0.0, _finite(parts[part.id], "Part opacity")))
                       for part in self._parts]
        # Caller mappings/value conversions may be reentrant. Recheck native
        # lifetime before either getter, and guard both arrays before writing.
        self._ensure_open()
        owned_buffers = (self._model_buffer, self._moc_buffer)
        native_parameters = self._array(self._library.csmGetParameterValues(self._model),
                                        ctypes.c_float, len(self._parameters))
        self._ensure_open()
        native_parts = self._array(self._library.csmGetPartOpacities(self._model),
                                   ctypes.c_float, len(self._parts))
        self._ensure_open()
        self._evaluated = False
        if parameter_values:
            native_parameters[:] = parameter_values
        if part_values:
            native_parts[:] = part_values
        # from_address views do not own their allocations. Keep both owners
        # locally alive through the complete commit, including getter failures.
        del owned_buffers
        return True

    def register_virtual_ids(self, parameter_ids=(), part_ids=()):
        """Register only explicitly selected missing IDs outside native memory."""
        self._ensure_open()
        try:
            if self._virtual is None:
                if (type(parameter_ids) in (tuple, list) and not parameter_ids
                        and type(part_ids) in (tuple, list) and not part_ids):
                    return True
                selected = VirtualState(tuple(self._parameter_catalogue), tuple(self._part_catalogue))
                selected.register_ids(parameter_ids, part_ids)
                self._ensure_open()
                self._virtual = selected
                return True
            return self._virtual.register_ids(parameter_ids, part_ids)
        except VirtualValueError as error:
            raise NativeCoreError(str(error)) from error

    @property
    def virtual_parameter_ids(self):
        self._ensure_open()
        return () if self._virtual is None else self._virtual.parameter_ids

    @property
    def virtual_part_ids(self):
        self._ensure_open()
        return () if self._virtual is None else self._virtual.part_ids

    def virtual_parameter_values(self):
        self._ensure_open()
        return MappingProxyType({}) if self._virtual is None else self._virtual.parameter_values()

    def virtual_part_opacities(self):
        self._ensure_open()
        return MappingProxyType({}) if self._virtual is None else self._virtual.part_opacities()

    def _registered_virtual_state(self):
        self._ensure_open()
        if self._virtual is None:
            raise NativeCoreError("Virtual IDs must be explicitly registered before writing.")
        return self._virtual

    def _ensure_virtual_registration(self, selected):
        self._ensure_open()
        if self._virtual is not selected:
            raise NativeCoreError("Virtual registration changed during frame admission.")

    def animation_parameter_values(self):
        """Detached real and registered virtual values for explicit animation use."""
        self._ensure_open()
        real = dict(self.parameter_values())
        self._ensure_open()
        return MappingProxyType(real | dict(self.virtual_parameter_values()))

    def animation_part_opacities(self):
        self._ensure_open()
        real = dict(self.part_opacities())
        self._ensure_open()
        return MappingProxyType(real | dict(self.virtual_part_opacities()))

    def set_virtual_parameter(self, id, value, weight=1.0):
        """Unclamped registered-only value update; real drawables stay unchanged."""
        self._ensure_open()
        try:
            self._registered_virtual_state().set_parameter(id, value, weight)
        except VirtualValueError as error:
            raise NativeCoreError(str(error)) from error
        return True

    def add_virtual_parameter(self, id, value, weight=1.0):
        self._ensure_open()
        try:
            self._registered_virtual_state().add_parameter(id, value, weight)
        except VirtualValueError as error:
            raise NativeCoreError(str(error)) from error
        return True

    def multiply_virtual_parameter(self, id, value, weight=1.0):
        self._ensure_open()
        try:
            self._registered_virtual_state().multiply_parameter(id, value, weight)
        except VirtualValueError as error:
            raise NativeCoreError(str(error)) from error
        return True

    def set_virtual_part_opacity(self, id, value):
        self._ensure_open()
        try:
            self._registered_virtual_state().set_part_opacity(id, value)
        except VirtualValueError as error:
            raise NativeCoreError(str(error)) from error
        return True

    def set_animation_frame_values(self, parameters: Mapping[str, float],
                                   parts: Mapping[str, float]) -> bool:
        """Admit real plus registered virtual maps before either native write."""
        self._ensure_open()
        if not isinstance(parameters, Mapping) or not isinstance(parts, Mapping):
            return False
        selected = self._virtual
        virtual_state = VirtualState() if selected is None else selected
        revision = virtual_state.revision
        parameter_ids, part_ids = virtual_state.parameter_ids, virtual_state.part_ids
        counts = len(parameters), len(parts)
        self._ensure_virtual_registration(selected)
        if counts != (len(self._parameters) + len(parameter_ids), len(self._parts) + len(part_ids)):
            return False
        parameters, parts = dict(parameters), dict(parts)
        self._ensure_virtual_registration(selected)
        try:
            virtual_state.validate_revision(revision)
        except VirtualValueError as error:
            raise NativeCoreError(str(error)) from error
        if (any(type(name) is not str for name in parameters)
                or any(type(name) is not str for name in parts)
                or parameters.keys() != self._parameter_catalogue.keys() | set(parameter_ids)
                or parts.keys() != self._part_catalogue.keys() | set(part_ids)):
            return False
        try:
            virtual = virtual_state.prepare_frame({name: parameters[name] for name in parameter_ids},
                                                   {name: parts[name] for name in part_ids})
            parameter_values = [min(parameter.maximum, max(parameter.minimum,
                _finite(parameters[parameter.id], "Parameter value")))
                for parameter in self._parameters]
            part_values = [min(1.0, max(0.0, _finite(parts[part.id], "Part opacity")))
                           for part in self._parts]
            self._ensure_virtual_registration(selected)
            virtual_state.validate_frame(virtual)
            owned_buffers = (self._model_buffer, self._moc_buffer)
            native_parameters = self._array(self._library.csmGetParameterValues(self._model),
                                            ctypes.c_float, len(self._parameters))
            self._ensure_virtual_registration(selected)
            native_parts = self._array(self._library.csmGetPartOpacities(self._model),
                                       ctypes.c_float, len(self._parts))
            self._ensure_virtual_registration(selected)
            virtual = virtual_state.validate_frame(virtual)
            self._evaluated = False
            if parameter_values:
                native_parameters[:] = parameter_values
            if part_values:
                native_parts[:] = part_values
            virtual_state.commit_frame(virtual)
            del owned_buffers
        except VirtualValueError as error:
            raise NativeCoreError(str(error)) from error
        return True

    def update(self) -> int:
        """Evaluate composition exactly once, without inspecting or drawing."""
        self._ensure_open()
        self._evaluated = False
        self._library.csmResetDrawableDynamicFlags(self._model)
        self._library.csmUpdateModel(self._model)
        self._generation += 1
        self._evaluated = True
        return self._generation

    def render_orders(self) -> tuple[int, ...]:
        self._ensure_evaluated()
        count = self._drawable_count + self._offscreen_count
        orders = tuple(self._array(self._library.csmGetRenderOrders(self._model), ctypes.c_int,
                                   count))
        if sorted(orders) != list(range(count)):
            raise NativeCoreError("Core render orders must form one drawable/offscreen permutation.")
        return orders

    def _ensure_evaluated(self):
        self._ensure_open()
        if not self._evaluated:
            raise NativeCoreError("Evaluate the current model before inspecting geometry.",
                                  code="model_not_evaluated")

    def _copy_drawable_geometry(self, pointers, native_counts, *, buffered=False):
        """Admit all current spans before copying, then validate copied bytes."""
        self._ensure_evaluated()
        generation = self._generation
        count = self._drawable_count
        if count == 0:
            return ((), (), (), ()), ((), (), (), ()), ((), (), (), ())
        limits = self._core.limits
        vertex_counts, index_counts, mask_counts = np.stack(tuple(
            np.frombuffer(values, dtype=_MASK_DTYPE) for values in native_counts))
        for values, maximum, label in (
                (vertex_counts, limits.max_vertices_per_drawable, "Vertex"),
                (index_counts, limits.max_indices_per_drawable, "Index"),
                (mask_counts, limits.max_total_masks, "Mask")):
            if np.any(values < 0) or np.any(values > maximum):
                raise NativeCoreError(f"{label} count is outside the allowed bounds.")
        if (vertex_counts.sum(dtype=np.int64) > limits.max_total_vertices
                or index_counts.sum(dtype=np.int64) > limits.max_total_indices
                or mask_counts.sum(dtype=np.int64) > limits.max_total_masks):
            raise NativeCoreError("Core geometry exceeds its aggregate count limits.")
        if np.any(index_counts % 3):
            raise NativeCoreError("Core triangle index counts must be multiples of three.")
        counts = np.stack((vertex_counts, vertex_counts, index_counts, mask_counts))
        item_types = (_CsmVector2, _CsmVector2, ctypes.c_ushort, ctypes.c_int)
        sizes = counts.astype(np.uint64) * np.array(
            [ctypes.sizeof(item_type) for item_type in item_types], dtype=np.uint64)[:, None]
        addresses = np.stack(tuple(np.frombuffer(values, dtype=_POINTER_DTYPE)
                                   for values in pointers))
        active = sizes != 0
        if np.any(active & (addresses == 0)):
            raise NativeCoreError("Core returned a null pointer for a nonempty array.")
        alignments = np.array([ctypes.alignment(item_type) for item_type in item_types],
                              dtype=np.uint64)[:, None]
        if np.any(active & (addresses % alignments != 0)):
            raise NativeCoreError("Core returned an incorrectly aligned array pointer.")
        # Check the complete span against either owned allocation. Subtraction
        # is paired with the end-address check, so unsigned wrap cannot admit it.
        owners = (self._model_buffer, self._moc_buffer)
        owned = np.zeros(addresses.shape, dtype=bool)
        for owner in owners:
            if owner is not None:
                end = owner.address + owner.size
                owned |= ((addresses >= owner.address) & (addresses <= end)
                          & (sizes <= np.uint64(end) - addresses))
        if np.any(active & ~owned):
            raise NativeCoreError("Core returned a pointer outside its owned MOC/model buffers.")
        raw_buffers = tuple(tuple(ctypes.string_at(address, size) if size else b""
                                  for address, size in zip(address_row, size_row))
                            for address_row, size_row in zip(addresses.tolist(), sizes.tolist()))
        self._ensure_evaluated()
        if self._generation != generation:
            raise NativeCoreError("Core generation changed while copying geometry.")
        # These NumPy views reference detached immutable bytes, never Core memory.
        views = tuple(np.frombuffer(b"".join(buffers), dtype=dtype)
                      for buffers, dtype in zip(raw_buffers,
                          (_VECTOR2_DTYPE, _VECTOR2_DTYPE, _INDEX_DTYPE, _MASK_DTYPE)))
        for vectors, label in zip(views[:2], ("Vertex", "UV")):
            finite = np.isfinite(vectors["X"]) & np.isfinite(vectors["Y"])
            if not finite.all():
                index = int(np.flatnonzero(~finite)[0])
                _finite(vectors["X"][index], label + " X")
                _finite(vectors["Y"][index], label + " Y")
        if np.any(views[2] >= np.repeat(vertex_counts, index_counts)):
            raise NativeCoreError("Core triangle indices must refer to existing vertices.")
        if np.any(views[3] < 0) or np.any(views[3] >= count):
            raise NativeCoreError("Core masks must refer to existing drawables.")
        canonical_dtypes = (_PACKED_VECTOR2_DTYPE, _PACKED_VECTOR2_DTYPE,
                            _PACKED_INDEX_DTYPE, _PACKED_MASK_DTYPE)
        count_rows = counts.tolist()
        buffers = tuple(_canonical_buffers(row, row_counts, view, dtype)
                        for row, row_counts, view, dtype in zip(raw_buffers, count_rows,
                                                              views, canonical_dtypes))
        sequences = []
        cache = []
        for index, (row, dtype, previous) in enumerate(zip(
                buffers, canonical_dtypes, self._geometry_copy_cache)):
            if buffered and index != 3:
                sequences.append(None)
                cache.append(previous)
                continue
            copied, candidates = _reuse_copied_sequences(row, dtype, previous)
            sequences.append(copied)
            cache.append(candidates)
        del owners
        return tuple(sequences), buffers, tuple(cache)

    def drawables(self) -> tuple[DrawableSnapshot, ...]:
        """Return the established eager, detached tuple snapshot API."""
        return self._drawables(buffered=False)

    def buffered_drawables(self) -> tuple[BufferedDrawableSnapshot, ...]:
        """Return fully admitted immutable buffers without vector/index tuples."""
        return self._drawables(buffered=True)

    def _drawables(self, *, buffered):
        self._ensure_evaluated()
        generation = self._generation
        owned_buffers = (self._model_buffer, self._moc_buffer)
        lib = self._library
        model = self._model
        count = self._drawable_count
        flags = self._array(lib.csmGetDrawableConstantFlags(model), ctypes.c_ubyte, count)
        dynamic = self._array(lib.csmGetDrawableDynamicFlags(model), ctypes.c_ubyte, count)
        blend_modes = self._array(lib.csmGetDrawableBlendModes(model), ctypes.c_int, count)
        multiply_colors = self._array(lib.csmGetDrawableMultiplyColors(model), _CsmVector4, count)
        screen_colors = self._array(lib.csmGetDrawableScreenColors(model), _CsmVector4, count)
        parents = self._array(lib.csmGetDrawableParentPartIndices(model), ctypes.c_int, count)
        textures = self._array(lib.csmGetDrawableTextureIndices(model), ctypes.c_int, count)
        opacities = self._array(lib.csmGetDrawableOpacities(model), ctypes.c_float, count)
        vertex_counts = self._array(lib.csmGetDrawableVertexCounts(model), ctypes.c_int, count)
        index_counts = self._array(lib.csmGetDrawableIndexCounts(model), ctypes.c_int, count)
        mask_counts = self._array(lib.csmGetDrawableMaskCounts(model), ctypes.c_int, count)
        vertices = self._array(lib.csmGetDrawableVertexPositions(model), ctypes.c_void_p, count)
        uvs = self._array(lib.csmGetDrawableVertexUvs(model), ctypes.c_void_p, count)
        indices = self._array(lib.csmGetDrawableIndices(model), ctypes.c_void_p, count)
        masks = self._array(lib.csmGetDrawableMasks(model), ctypes.c_void_p, count)
        orders = self.render_orders()
        geometry, buffer_rows, cache = self._copy_drawable_geometry(
            (vertices, uvs, indices, masks), (vertex_counts, index_counts, mask_counts),
            buffered=buffered)
        flags, dynamic, blend_modes, multiply_colors, screen_colors, parents, textures, opacities = (
            _copy_drawable_state((flags, dynamic, blend_modes, multiply_colors, screen_colors,
                                  parents, textures, opacities), len(self._parts)))
        result = []
        drawable_buffers = tuple(zip(*buffer_rows))
        for index in range(count):
            if buffered:
                buffers = drawable_buffers[index]
                result.append(BufferedDrawableSnapshot(
                    index, self._drawable_ids[index], textures[index], flags[index],
                    dynamic[index], opacities[index], orders[index],
                    len(buffers[0]) // _PACKED_VECTOR2_DTYPE.itemsize,
                    len(buffers[2]) // _PACKED_INDEX_DTYPE.itemsize, geometry[3][index], buffers,
                    blend_modes[index], multiply_colors[index], screen_colors[index], parents[index]))
            else:
                result.append(DrawableSnapshot(
                    index, self._drawable_ids[index], textures[index], flags[index],
                    dynamic[index], opacities[index], orders[index],
                    geometry[0][index], geometry[1][index], geometry[2][index], geometry[3][index],
                    blend_modes[index], multiply_colors[index], screen_colors[index], parents[index]))
        # Grant local-copy provenance only after every drawable and aggregate
        # check succeeded. The recorded containers consist solely of detached
        # immutable Python float/int tuples and bytes, never borrowed views.
        self._ensure_evaluated()
        if self._generation != generation:
            raise NativeCoreError("Core generation changed while copying geometry.")
        token, fields = ((_BUFFERED_NATIVE_COPY_TOKEN, _BUFFERED_NATIVE_COPY_FIELDS)
                         if buffered else (_NATIVE_COPY_TOKEN, _NATIVE_COPY_FIELDS))
        for drawable, buffers in zip(result, drawable_buffers):
            original = tuple(getattr(drawable, name) for name in fields)
            object.__setattr__(drawable, "_admission", (token, original, buffers))
        frame = tuple(result)
        self._geometry_copy_cache = cache
        del owned_buffers
        return frame

    def close(self):
        if threading.current_thread() is not self._owner_thread:
            raise NativeCoreError("The Core model belongs to another thread.", code="wrong_thread")
        if self._closed:
            return
        self._closed = True
        self._evaluated = False
        self._geometry_copy_cache = ((), (), (), ())
        if self._virtual is not None:
            self._virtual.close()
        # Core allocates in caller memory. There is no guessed native destructor;
        # discard model memory before the MOC that it references (PDF page 18).
        self._model = None
        self._model_buffer = None
        self._moc = None
        self._moc_buffer = None

    def __enter__(self):
        self._ensure_open()
        return self

    def __exit__(self, *_):
        self.close()
