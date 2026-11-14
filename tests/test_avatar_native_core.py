import ctypes
from copy import deepcopy
from dataclasses import FrozenInstanceError, replace
import math
from concurrent.futures import ThreadPoolExecutor
import struct
import weakref

import numpy as np

import pytest

from amika.avatar import native_core
from amika.avatar.native_animation import AnimationController
from amika.avatar.native_core import (
    ABI_PROFILE,
    AlphaBlendType,
    BufferedDrawableSnapshot,
    CanvasInfo,
    CoreLimits,
    ColorBlendType,
    DrawableFlags,
    DrawableSnapshot,
    DynamicDrawableFlags,
    NativeCore,
    NativeCoreError,
    REQUIRED_EXPORTS,
    SUPPORTED_CORE_VERSIONS,
    _AlignedBuffer,
    _CsmVector2,
    _CsmVector4,
    is_native_drawable_copy,
    native_drawable_buffers,
    native_drawable_layout,
)


@pytest.mark.parametrize("alignment", [16, 64, 128])
@pytest.mark.parametrize("size", [1, 17, 257])
def test_aligned_buffer_owns_exact_usable_region(alignment, size):
    buffer = _AlignedBuffer(size, alignment, 1024)
    assert buffer.address % alignment == 0
    assert buffer.pointer.value == buffer.address
    assert buffer.contains(buffer.address, size)
    assert not buffer.contains(buffer.address - 1, 1)
    assert not buffer.contains(buffer.address, size + 1)
    assert not buffer.contains(buffer.address + size, 1)
    snapshot = b"m" * size
    buffer.copy_from(snapshot)
    assert ctypes.string_at(buffer.address, size) == snapshot


@pytest.mark.parametrize("size", [0, -1, 1025, True, 1.5])
def test_aligned_buffer_rejects_invalid_size_before_allocation(size):
    with pytest.raises(NativeCoreError, match="size"):
        _AlignedBuffer(size, 16, 1024)


@pytest.mark.parametrize("alignment", [0, -1, 3, True, 16.5])
def test_aligned_buffer_rejects_invalid_alignment(alignment):
    with pytest.raises(NativeCoreError, match="alignment"):
        _AlignedBuffer(16, alignment, 1024)


def test_owned_buffer_rejects_different_snapshot_size():
    buffer = _AlignedBuffer(16, 16, 1024)
    with pytest.raises(NativeCoreError, match="snapshot size"):
        buffer.copy_from(b"short")


@pytest.mark.parametrize("limit", [0, -1, True, 1.5])
def test_limits_reject_nonpositive_or_noninteger_bounds(limit):
    with pytest.raises(ValueError, match="positive integer"):
        CoreLimits(max_parameters=limit)


def test_limits_preserve_native_size_and_index_width():
    with pytest.raises(ValueError, match="unsigned 16-bit"):
        CoreLimits(max_vertices_per_drawable=65_537)
    with pytest.raises(ValueError, match="unsigned 32-bit"):
        CoreLimits(max_model_bytes=0x1_0000_0000)


def test_copied_geometry_and_canvas_snapshots_are_immutable():
    drawable = DrawableSnapshot(0, "mesh", 0, 0, 1, 1.0, 0,
                                ((0.0, 0.0),), ((0.0, 0.0),), (0, 0, 0), ())
    assert drawable.visible
    with pytest.raises(FrozenInstanceError):
        drawable.opacity = 0.0
    canvas = CanvasInfo((2.0, 2.0), (1.0, 1.0), 100.0)
    with pytest.raises(FrozenInstanceError):
        canvas.pixels_per_unit = 1.0


class FakeFunction:
    def __init__(self, library, name, callback):
        self.library = library
        self.name = name
        self.callback = callback

    def __call__(self, *args):
        self.library.calls.append(self.name)
        return self.callback(*args)


class Arena:
    """Put fake getter storage in the caller-owned allocation, without a DLL."""

    def __init__(self, address, size):
        self.address = address
        self.size = size
        self.offset = 64

    def array(self, item_type, values):
        alignment = ctypes.alignment(item_type)
        self.offset = (self.offset + alignment - 1) & -alignment
        result_type = item_type * len(values)
        assert self.offset + ctypes.sizeof(result_type) < self.size
        result = result_type.from_address(self.address + self.offset)
        self.offset += ctypes.sizeof(result_type)
        result[:] = values
        return result

    def ids(self, values):
        strings = [self.array(ctypes.c_ubyte, value.encode("utf-8") + b"\0") for value in values]
        return self.array(ctypes.c_void_p, [ctypes.addressof(value) for value in strings])


class FakeDll:
    def __init__(self, **overrides):
        self.calls = []
        self.version = 0x0600_0001
        self.moc_version = 5
        self.latest_moc_version = 6
        self.consistency = 1
        self.model_size = 16_384
        self.parameter_count = 2
        self.part_count = 1
        self.drawable_count = 2
        self.offscreen_count = 0
        self.invalid_moc_pointer = False
        self.invalid_model_pointer = False
        self.before_catalogue = None
        self.canvas_values = (200.0, 200.0, 100.0, 100.0, 100.0)
        self.update_failure = False
        vars(self).update(overrides)
        callbacks = {
            "csmGetVersion": lambda: self.version,
            "csmGetMocVersion": lambda address, size: self.moc_version,
            "csmGetLatestMocVersion": lambda: self.latest_moc_version,
            "csmHasMocConsistency": lambda address, size: self.consistency,
            "csmReviveMocInPlace": self._revive,
            "csmGetSizeofModel": lambda moc: self.model_size,
            "csmInitializeModelInPlace": self._initialize,
            "csmReadCanvasInfo": self._canvas,
            "csmUpdateModel": self._update,
            "csmResetDrawableDynamicFlags": self._reset,
            "csmGetParameterCount": lambda model: self.parameter_count,
            "csmGetPartCount": lambda model: self.part_count,
            "csmGetDrawableCount": lambda model: self.drawable_count,
            "csmGetOffscreenCount": lambda model: self.offscreen_count,
        }
        getters = {
            "csmGetParameterIds": "parameter_ids",
            "csmGetParameterMinimumValues": "minimums",
            "csmGetParameterMaximumValues": "maximums",
            "csmGetParameterDefaultValues": "defaults",
            "csmGetParameterValues": "values",
            "csmGetPartIds": "part_ids",
            "csmGetPartOpacities": "part_values",
            "csmGetPartParentPartIndices": "part_parents",
            "csmGetDrawableIds": "drawable_ids",
            "csmGetDrawableConstantFlags": "flags",
            "csmGetDrawableDynamicFlags": "dynamic",
            "csmGetDrawableBlendModes": "blend_modes",
            "csmGetDrawableMultiplyColors": "multiply_colors",
            "csmGetDrawableScreenColors": "screen_colors",
            "csmGetDrawableParentPartIndices": "drawable_parents",
            "csmGetDrawableTextureIndices": "textures",
            "csmGetRenderOrders": "orders",
            "csmGetDrawableOpacities": "opacities",
            "csmGetDrawableMaskCounts": "mask_counts",
            "csmGetDrawableMasks": "masks",
            "csmGetDrawableVertexCounts": "vertex_counts",
            "csmGetDrawableVertexPositions": "vertices",
            "csmGetDrawableVertexUvs": "uvs",
            "csmGetDrawableIndexCounts": "index_counts",
            "csmGetDrawableIndices": "indices",
        }
        for name, attribute in getters.items():
            callbacks[name] = lambda model, attribute=attribute: getattr(self, attribute)
        for name in REQUIRED_EXPORTS:
            setattr(self, name, FakeFunction(self, name, callbacks[name]))

    def _revive(self, pointer, size):
        assert pointer.value % 64 == 0
        assert ctypes.string_at(pointer, 4) == b"MOC3"
        return ctypes.c_void_p(pointer.value + size if self.invalid_moc_pointer else pointer.value)

    def _initialize(self, moc, pointer, size):
        assert pointer.value % 16 == 0
        arena = Arena(pointer.value, size)
        self.parameter_ids = arena.ids(["ParamAngleX", "ParamEyeLOpen"])
        self.minimums = arena.array(ctypes.c_float, [-30.0, 0.0])
        self.maximums = arena.array(ctypes.c_float, [30.0, 1.0])
        self.defaults = arena.array(ctypes.c_float, [0.0, 1.0])
        self.values = arena.array(ctypes.c_float, [0.0, 1.0])
        part_count = self.part_count if 0 <= self.part_count <= 16_384 else 0
        part_ids = ["PartBody" if index == 0 else f"Part{index}" for index in range(part_count)]
        self.part_ids = arena.ids(part_ids)
        self.part_values = arena.array(ctypes.c_float, [1.0] * part_count)
        self.part_parents = arena.array(ctypes.c_int, [-1] * part_count)
        self.drawable_ids = arena.ids(["mesh", "skinning"])
        self.flags = arena.array(ctypes.c_ubyte, [4, 0])
        self.dynamic = arena.array(ctypes.c_ubyte, [1, 0])
        self.blend_modes = arena.array(ctypes.c_int, [0, 0])
        self.multiply_colors = arena.array(_CsmVector4, [(1.0, 1.0, 1.0, 1.0)] * 2)
        self.screen_colors = arena.array(_CsmVector4, [(0.0, 0.0, 0.0, 1.0)] * 2)
        self.drawable_parents = arena.array(ctypes.c_int, [0 if part_count else -1, -1])
        self.textures = arena.array(ctypes.c_int, [0, 0])
        self.orders = arena.array(ctypes.c_int, [1, 0] + list(range(2, 2 + self.offscreen_count)))
        self.opacities = arena.array(ctypes.c_float, [1.0, 0.0])
        self.vertex_counts = arena.array(ctypes.c_int, [3, 0])
        self.index_counts = arena.array(ctypes.c_int, [3, 0])
        self.mask_counts = arena.array(ctypes.c_int, [0, 0])
        self.vertex_data = arena.array(_CsmVector2, [(0.0, 0.0), (1.0, 0.0), (0.0, 1.0)])
        self.uv_data = arena.array(_CsmVector2, [(0.0, 0.0), (1.0, 0.0), (0.0, 1.0)])
        self.index_data = arena.array(ctypes.c_ushort, [0, 1, 2])
        self.vertices = arena.array(ctypes.c_void_p, [ctypes.addressof(self.vertex_data), 1])
        self.uvs = arena.array(ctypes.c_void_p, [ctypes.addressof(self.uv_data), 1])
        self.indices = arena.array(ctypes.c_void_p, [ctypes.addressof(self.index_data), 1])
        self.masks = arena.array(ctypes.c_void_p, [1, 1])
        self.mask_data = arena.array(ctypes.c_int, [1, 1, 1])
        if self.before_catalogue:
            self.before_catalogue(self)
        return ctypes.c_void_p(pointer.value + size if self.invalid_model_pointer else pointer.value)

    def _canvas(self, model, size, origin, unit):
        width, height, x, y, scale = self.canvas_values
        ctypes.cast(size, ctypes.POINTER(_CsmVector2))[0] = _CsmVector2(width, height)
        ctypes.cast(origin, ctypes.POINTER(_CsmVector2))[0] = _CsmVector2(x, y)
        ctypes.cast(unit, ctypes.POINTER(ctypes.c_float))[0] = scale

    def _reset(self, model):
        self.dynamic[:] = [0, 0]

    def _update(self, model):
        if self.update_failure:
            raise RuntimeError("synthetic update failure")
        self.dynamic[0] = 1
        self.opacities[0] = self.part_values[0] if self.part_count else 1.0
        self.vertex_data[1].X = 1.0 + self.values[0] / 30.0


def fake_model(**overrides):
    library = FakeDll(**overrides)
    core = NativeCore.from_library(library)
    return core.create_model(b"MOC3" + b"\0" * 124), library, core


def test_missing_verified_header_pin_still_blocks_dll_loading(tmp_path, monkeypatch):
    selected = tmp_path / "Live2DCubismCore.dll"
    selected.write_bytes(b"fixture-not-a-dll")
    monkeypatch.setattr(ctypes, "CDLL", lambda *args, **kwargs: pytest.fail("Real DLL load"))
    monkeypatch.setattr(native_core, "VERIFIED_HEADER_SHA256", None)
    assert native_core.VERIFIED_HEADER_SHA256 is None
    with pytest.raises(NativeCoreError) as error:
        NativeCore.from_dll(selected)
    assert error.value.code == "header_unverified"


def test_reviewed_profile_pins_exact_official_header_and_acquired_core_version():
    assert native_core.VERIFIED_HEADER_SHA256 == (
        "6f1802780d1eb36ff39705e0764f9eeed9b41c313a13ac155270c6f4ad51d53f")
    assert ABI_PROFILE == "cubism-native-sdk-5-r.5-core-6.0.1"
    assert SUPPORTED_CORE_VERSIONS == (0x0600_0001,)
    assert native_core.MOC_ALIGNMENT == 64
    assert native_core.MODEL_ALIGNMENT == 16
    assert native_core.DRAWABLE_VISIBLE_FLAG == 1


@pytest.mark.parametrize("selected", ["Live2DCubismCore.dll", "wrong.txt"])
def test_loader_requires_explicit_absolute_dll_path(selected):
    with pytest.raises(NativeCoreError) as error:
        NativeCore.from_dll(selected)
    assert error.value.code == "invalid_dll_path"


def test_loader_rejects_missing_or_directory_selection(tmp_path):
    with pytest.raises(NativeCoreError, match="unavailable"):
        NativeCore.from_dll(tmp_path / "missing.dll")
    folder = tmp_path / "folder.dll"
    folder.mkdir()
    with pytest.raises(NativeCoreError, match="not a DLL file"):
        NativeCore.from_dll(folder)


def test_fake_api_cannot_admit_a_ctypes_native_library():
    # Allocate only the Python CDLL wrapper, without calling its loader.
    wrapper = ctypes.CDLL.__new__(ctypes.CDLL)
    with pytest.raises(NativeCoreError) as error:
        NativeCore.from_library(wrapper)
    assert error.value.code == "header_unverified"


def test_fake_api_cannot_admit_wrapped_native_function_pointers():
    library = FakeDll()
    # This callback is Python-only; it still exercises rejection of the ctypes
    # function-pointer type that would otherwise wrap actual DLL exports.
    library.csmGetVersion = ctypes.CFUNCTYPE(ctypes.c_uint)(lambda: 0x0600_0001)
    with pytest.raises(NativeCoreError) as error:
        NativeCore.from_library(library)
    assert error.value.code == "header_unverified"


def test_future_verified_loader_uses_only_selected_path_and_system32(tmp_path, monkeypatch):
    selected = tmp_path / "Live2DCubismCore.dll"
    selected.write_bytes(b"fixture-not-a-dll")
    calls = []
    library = FakeDll()
    monkeypatch.setattr(native_core, "VERIFIED_HEADER_SHA256", "0" * 64)
    monkeypatch.setattr(native_core.sys, "platform", "win32")
    def fake_loader(path, *, winmode):
        calls.append((path, winmode))
        return library
    monkeypatch.setattr(ctypes, "CDLL", fake_loader)
    core = NativeCore.from_dll(selected)
    assert calls == [(str(selected.resolve()), 0x800)]
    assert core.version == 0x0600_0001


def test_future_verified_loader_rejects_other_platforms_before_loading(tmp_path, monkeypatch):
    selected = tmp_path / "Live2DCubismCore.dll"
    selected.write_bytes(b"fixture-not-a-dll")
    monkeypatch.setattr(native_core, "VERIFIED_HEADER_SHA256", "0" * 64)
    monkeypatch.setattr(native_core.sys, "platform", "linux")
    monkeypatch.setattr(ctypes, "CDLL", lambda *args, **kwargs: pytest.fail("DLL load"))
    with pytest.raises(NativeCoreError) as error:
        NativeCore.from_dll(selected)
    assert error.value.code == "unsupported_platform"


def test_public_abi_uses_unsigned_sizes_byte_flags_ushort_indices_and_float_vectors():
    library = FakeDll()
    core = NativeCore.from_library(library)
    assert core.version in SUPPORTED_CORE_VERSIONS
    assert core.version_string == "6.0.1"
    assert library.csmGetVersion.restype is ctypes.c_uint
    assert library.csmGetMocVersion.restype is ctypes.c_uint
    assert library.csmHasMocConsistency.argtypes == [ctypes.c_void_p, ctypes.c_uint]
    assert library.csmGetDrawableDynamicFlags.restype._type_ is ctypes.c_ubyte
    assert library.csmGetDrawableIndices.restype._type_._type_ is ctypes.c_ushort
    assert library.csmGetDrawableMasks.restype._type_._type_ is ctypes.c_int
    assert library.csmGetDrawableVertexPositions.restype._type_._type_ is _CsmVector2
    assert library.csmGetRenderOrders.restype._type_ is ctypes.c_int
    assert library.csmGetDrawableBlendModes.restype._type_ is ctypes.c_int
    assert library.csmGetDrawableParentPartIndices.restype._type_ is ctypes.c_int
    assert library.csmGetPartParentPartIndices.restype._type_ is ctypes.c_int
    assert library.csmGetDrawableMultiplyColors.restype._type_ is _CsmVector4
    assert library.csmGetDrawableScreenColors.restype._type_ is _CsmVector4
    assert ctypes.sizeof(_CsmVector2) == 8
    assert ctypes.sizeof(_CsmVector4) == 16
    assert "csmGetDrawableRenderOrders" not in REQUIRED_EXPORTS


def test_missing_modern_export_and_unknown_core_version_stop_before_moc_calls():
    library = FakeDll()
    del library.csmGetRenderOrders
    with pytest.raises(NativeCoreError) as error:
        NativeCore.from_library(library)
    assert error.value.code == "missing_export"
    assert not library.calls
    for version in (0x0503_0000, 0x0600_0000, 0x0600_0002):
        library = FakeDll(version=version)
        with pytest.raises(NativeCoreError) as error:
            NativeCore.from_library(library)
        assert error.value.code == "unsupported_core_version"
        assert library.calls == ["csmGetVersion"]


@pytest.mark.parametrize("moc", [b"", b"bad!", bytearray(b"MOC3")])
def test_invalid_or_mutable_moc_never_reaches_core(moc):
    library = FakeDll()
    core = NativeCore.from_library(library)
    library.calls.clear()
    with pytest.raises(NativeCoreError, match="immutable MOC3"):
        core.create_model(moc)
    assert not library.calls


def test_size_version_and_consistency_checks_precede_revive_and_model_allocation():
    library = FakeDll()
    core = NativeCore.from_library(library, limits=CoreLimits(max_moc_bytes=4))
    library.calls.clear()
    with pytest.raises(NativeCoreError, match="bounded"):
        core.create_model(b"MOC3too-large")
    assert not library.calls
    for override in ({"moc_version": 0}, {"moc_version": 7}, {"consistency": 0}):
        library = FakeDll(**override)
        core = NativeCore.from_library(library)
        with pytest.raises(NativeCoreError):
            core.create_model(b"MOC3")
        assert "csmReviveMocInPlace" not in library.calls


def test_header_defined_moc_format_six_is_accepted_by_compatible_core():
    model, library, _ = fake_model(moc_version=6)
    assert model.moc_version == 6
    assert library.latest_moc_version == 6
    model.update()
    assert model.drawables()


@pytest.mark.parametrize("overrides", [
    {"invalid_moc_pointer": True}, {"invalid_model_pointer": True},
    {"model_size": 0}, {"model_size": 0xFFFF_FFFF},
])
def test_core_returned_ownership_and_model_size_are_checked(overrides):
    with pytest.raises(NativeCoreError):
        fake_model(**overrides)


def test_catalogues_values_and_geometry_are_copied_and_owned_until_close():
    model, library, core = fake_model()
    assert model.parameters[0].id == "ParamAngleX"
    assert model.parameter_catalogue["ParamAngleX"].minimum == -30.0
    assert model.parts[0].id == "PartBody"
    assert model.canvas == CanvasInfo((200.0, 200.0), (100.0, 100.0), 100.0)
    saved_values = model.parameter_values()
    saved_parts = model.part_opacities()
    assert saved_values == {"ParamAngleX": 0.0, "ParamEyeLOpen": 1.0}
    assert saved_parts == {"PartBody": 1.0}
    with pytest.raises(TypeError):
        saved_values["ParamAngleX"] = 20.0
    with pytest.raises(TypeError):
        model.parameter_catalogue["new"] = model.parameters[0]
    model.update()
    snapshot = model.drawables()
    assert snapshot[0].vertices == ((0.0, 0.0), (1.0, 0.0), (0.0, 1.0))
    assert snapshot[0].indices == (0, 1, 2)
    assert snapshot[0].visible
    assert not snapshot[1].visible
    assert snapshot[1].indices == snapshot[1].vertices == snapshot[1].masks == ()
    model.set_parameter("ParamAngleX", 30.0)
    model.set_part_opacity("PartBody", 0.5)
    model.update()
    assert model.drawables()[0].vertices[1] == (2.0, 0.0)
    assert model.drawables()[0].opacity == 0.5
    assert saved_values["ParamAngleX"] == 0.0
    assert saved_parts["PartBody"] == 1.0
    assert snapshot[0].vertices[1] == (1.0, 0.0)
    assert snapshot[0].opacity == 1.0
    assert model._core is core
    assert model._library is library
    model.close()
    assert model._model_buffer is None and model._moc_buffer is None
    assert snapshot[0].vertices[1] == (1.0, 0.0)


def test_parameter_composition_is_clamped_before_explicit_evaluation():
    model, library, _ = fake_model()
    library.calls.clear()
    assert model.set_parameter("ParamAngleX", 90.0)
    assert model.set_part_opacity("PartBody", -2.0)
    assert model.parameter_values()["ParamAngleX"] == 30.0
    assert model.part_opacities()["PartBody"] == 0.0
    assert not model.set_parameter("missing", 10.0)
    assert not model.set_part_opacity("missing", 1.0)
    assert "csmUpdateModel" not in library.calls
    with pytest.raises(NativeCoreError) as error:
        model.drawables()
    assert error.value.code == "model_not_evaluated"
    library.calls.clear()
    assert model.update() == 1
    assert library.calls == ["csmResetDrawableDynamicFlags", "csmUpdateModel"]
    library.calls.clear()
    assert model.drawables()[0].opacity == 0.0
    assert "csmUpdateModel" not in library.calls
    assert "csmResetDrawableDynamicFlags" not in library.calls
    assert model.generation == 1
    model.set_parameter("ParamAngleX", 0.0)
    with pytest.raises(NativeCoreError, match="Evaluate"):
        model.render_orders()
    assert model.update() == 2


@pytest.mark.parametrize("value", [math.nan, math.inf, -math.inf])
def test_nonfinite_writes_do_not_change_native_state_or_evaluation(value):
    model, library, _ = fake_model()
    model.update()
    library.calls.clear()
    with pytest.raises(NativeCoreError, match="finite"):
        model.set_parameter("ParamAngleX", value)
    with pytest.raises(NativeCoreError, match="finite"):
        model.set_part_opacity("PartBody", value)
    assert not library.calls
    assert model.drawables()[0].vertices[1] == (1.0, 0.0)


def test_bulk_frame_commit_clamps_in_catalogue_order_and_fetches_each_buffer_once():
    model, library, _ = fake_model(part_count=2)
    model.update()
    library.calls.clear()
    assert model.set_frame_values({"ParamEyeLOpen": -2., "ParamAngleX": 90.},
                                  {"Part1": 2., "PartBody": -.5})
    assert tuple(library.values) == (30., 0.)
    assert tuple(library.part_values) == (0., 1.)
    assert library.calls == ["csmGetParameterValues", "csmGetPartOpacities"]
    assert model.generation == 1
    with pytest.raises(NativeCoreError, match="Evaluate"):
        model.drawables()
    model.update()
    assert model.drawables()[0].opacity == 0.
    model.close()


@pytest.mark.parametrize("target", ["parameter", "part"])
@pytest.mark.parametrize("invalid", [math.nan, math.inf, -math.inf])
def test_bulk_frame_late_nonfinite_values_preserve_both_buffers_and_evaluation(target, invalid):
    model, library, _ = fake_model(part_count=2)
    model.update()
    parameters = {"ParamAngleX": 20., "ParamEyeLOpen": .5}
    parts = {"PartBody": .3, "Part1": .4}
    if target == "parameter":
        parameters["ParamEyeLOpen"] = invalid
    else:
        parts["Part1"] = invalid
    library.calls.clear()
    with pytest.raises(NativeCoreError, match="finite"):
        model.set_frame_values(parameters, parts)
    assert tuple(library.values) == (0., 1.)
    assert tuple(library.part_values) == (1., 1.)
    assert not library.calls and model._evaluated and model.generation == 1
    model.close()


@pytest.mark.parametrize("parameters,parts", [
    ({"ParamAngleX": 10.}, {"PartBody": .5}),
    ({"ParamAngleX": 10., "ParamEyeLOpen": .5, "missing": 0.}, {"PartBody": .5}),
    ({"ParamAngleX": 10., "ParamEyeLOpen": .5}, {}),
    ({"ParamAngleX": 10., "ParamEyeLOpen": .5}, {"missing": .5}),
    ([], {"PartBody": .5}),
    ({"ParamAngleX": 10., "ParamEyeLOpen": .5}, []),
])
def test_bulk_frame_requires_both_complete_catalogues_before_native_access(parameters, parts):
    model, library, _ = fake_model()
    model.update()
    library.calls.clear()
    assert not model.set_frame_values(parameters, parts)
    assert tuple(library.values) == (0., 1.) and tuple(library.part_values) == (1.,)
    assert not library.calls and model._evaluated and model.generation == 1
    model.close()


@pytest.mark.parametrize("invalid,error", [(None, "null"), (1, "aligned"), (4, "owned")])
def test_bulk_frame_guards_second_buffer_before_mutating_first(invalid, error):
    model, library, _ = fake_model()
    model.update()
    original_parts = library.part_values
    library.part_values = invalid
    library.calls.clear()
    with pytest.raises(NativeCoreError, match=error):
        model.set_frame_values({"ParamAngleX": 20., "ParamEyeLOpen": .5}, {"PartBody": .3})
    assert tuple(library.values) == (0., 1.) and tuple(original_parts) == (1.,)
    assert library.calls == ["csmGetParameterValues", "csmGetPartOpacities"]
    assert model._evaluated and model.generation == 1
    model.close()


def test_bulk_frame_second_getter_exception_preserves_both_buffers_and_evaluation():
    model, library, _ = fake_model()
    model.update()
    def failure(model):
        raise RuntimeError("synthetic part getter failure")
    library.csmGetPartOpacities.callback = failure
    library.calls.clear()
    with pytest.raises(RuntimeError, match="synthetic part getter"):
        model.set_frame_values({"ParamAngleX": 20., "ParamEyeLOpen": .5}, {"PartBody": .3})
    assert tuple(library.values) == (0., 1.) and tuple(library.part_values) == (1.,)
    assert library.calls == ["csmGetParameterValues", "csmGetPartOpacities"]
    assert model._evaluated and model.generation == 1
    model.close()


@pytest.mark.parametrize("parameter_count,part_count", [(0, 0), (0, 1), (2, 0)])
def test_bulk_frame_handles_empty_native_catalogues_without_array_assignment(parameter_count, part_count):
    model, library, _ = fake_model(parameter_count=parameter_count, part_count=part_count)
    parameters = {info.id: info.default for info in model.parameters}
    parts = {part.id: .5 for part in model.parts}
    library.calls.clear()
    assert model.set_frame_values(parameters, parts)
    assert library.calls == ["csmGetParameterValues", "csmGetPartOpacities"]
    assert not model._evaluated and model.generation == 0
    model.close()


def test_bulk_frame_rechecks_lifetime_after_caller_value_conversion():
    model, library, _ = fake_model()
    class ClosingValue:
        def __float__(self):
            model.close()
            return 1.
    library.calls.clear()
    with pytest.raises(NativeCoreError) as error:
        model.set_frame_values({"ParamAngleX": ClosingValue(), "ParamEyeLOpen": .5},
                               {"PartBody": .3})
    assert error.value.code == "model_closed" and not library.calls


def test_bulk_empty_parameter_getter_cannot_close_model_before_part_getter():
    model, library, _ = fake_model(parameter_count=0)
    def closing_getter(pointer):
        model.close()
        return library.values
    library.csmGetParameterValues.callback = closing_getter
    library.calls.clear()
    with pytest.raises(NativeCoreError) as error:
        model.set_frame_values({}, {"PartBody": .3})
    assert error.value.code == "model_closed"
    assert library.calls == ["csmGetParameterValues"]


def test_animation_bridge_uses_one_bulk_write_and_one_readback_per_buffer_per_tick():
    model, library, _ = fake_model()
    controller = AnimationController(model)
    library.calls.clear()
    frame = controller.evaluate(.1, .1, offsets={"ParamAngleX": 10.},
                                part_overrides={"PartBody": .5})
    assert frame.parameters == {"ParamAngleX": 10., "ParamEyeLOpen": 1.}
    assert frame.part_opacities == {"PartBody": .5}
    assert frame.drawables[0].vertices[1][0] == pytest.approx(1. + 10. / 30.)
    assert frame.drawables[0].opacity == .5 and frame.generation == 1
    assert library.calls[:4] == ["csmGetParameterValues", "csmGetPartOpacities",
                                "csmResetDrawableDynamicFlags", "csmUpdateModel"]
    assert library.calls[-2:] == ["csmGetParameterValues", "csmGetPartOpacities"]
    assert library.calls.count("csmGetParameterValues") == 2
    assert library.calls.count("csmGetPartOpacities") == 2
    assert library.calls.count("csmUpdateModel") == 1
    model.close()


def test_explicit_virtual_registration_preserves_real_catalogues_and_strict_default_apis():
    model, library, _ = fake_model()
    assert model.register_virtual_ids(("missing",), ("missing",))
    assert model.virtual_parameter_ids == model.virtual_part_ids == ("missing",)
    assert len(model.parameters) == 2 and len(model.parameter_catalogue) == 2 and len(model.parts) == 1
    assert model.parameter_values() == {"ParamAngleX": 0., "ParamEyeLOpen": 1.}
    assert model.part_opacities() == {"PartBody": 1.}
    assert not model.set_parameter("missing", 4.) and not model.set_part_opacity("missing", .5)
    assert model.virtual_parameter_values() == model.virtual_part_opacities() == {"missing": 0.}
    model.update()
    generation, vertices = model.generation, model.drawables()[0].vertices
    library.calls.clear()
    assert model.set_virtual_parameter("missing", 4.)
    assert model.set_virtual_part_opacity("missing", -2.)
    assert not library.calls and model.generation == generation and model._evaluated
    assert model.drawables()[0].vertices == vertices
    assert model.set_frame_values({"ParamAngleX": 2., "ParamEyeLOpen": .7}, {"PartBody": .3})
    assert model.virtual_parameter_values() == {"missing": 4.}
    assert model.virtual_part_opacities() == {"missing": -2.}
    model.close()


def test_virtual_feature_does_not_restrict_configured_real_only_id_admission():
    long_id = "p" * 300
    def configure(library):
        arena = Arena(library.parameter_ids[0] - 64, library.model_size)
        arena.offset = 4096
        library.parameter_ids = arena.ids((long_id, "ParamEyeLOpen"))
    library = FakeDll(before_catalogue=configure)
    core = NativeCore.from_library(library, limits=CoreLimits(max_id_bytes=512))
    model = core.create_model(b"MOC3" + b"\0" * 124)
    assert model.parameters[0].id == long_id and model.virtual_parameter_ids == ()
    assert model.register_virtual_ids() and model._virtual is None
    assert model.set_parameter(long_id, 10.)
    assert model.set_animation_frame_values({long_id: 15., "ParamEyeLOpen": 1.}, {"PartBody": .5})
    assert model.animation_parameter_values()[long_id] == 15.
    model.close()


def test_virtual_registration_is_atomic_and_unregistered_writes_are_rejected_without_native_calls():
    model, library, _ = fake_model()
    library.calls.clear()
    with pytest.raises(NativeCoreError):
        model.register_virtual_ids(("valid",), ("PartBody",))
    assert model.virtual_parameter_ids == model.virtual_part_ids == ()
    for operation in (lambda: model.set_virtual_parameter("unselected", 1.),
                      lambda: model.add_virtual_parameter("unselected", 1.),
                      lambda: model.multiply_virtual_parameter("unselected", 1.),
                      lambda: model.set_virtual_part_opacity("unselected", 1.)):
        with pytest.raises(NativeCoreError):
            operation()
    assert not library.calls
    model.close()


def test_complete_animation_frame_commits_real_clamps_and_unclamped_virtual_float32_values_together():
    model, library, _ = fake_model()
    model.register_virtual_ids(("missing",), ("missing",))
    library.calls.clear()
    assert model.set_animation_frame_values(
        {"ParamAngleX": 90., "ParamEyeLOpen": -1., "missing": -.1},
        {"PartBody": -1., "missing": 2.5})
    assert tuple(library.values) == (30., 0.) and tuple(library.part_values) == (0.,)
    assert library.calls == ["csmGetParameterValues", "csmGetPartOpacities"]
    assert model.virtual_parameter_values()["missing"] == struct.unpack("<f", struct.pack("<f", -.1))[0]
    assert model.virtual_part_opacities() == {"missing": 2.5}
    combined = model.animation_parameter_values()
    assert combined == {"ParamAngleX": 30., "ParamEyeLOpen": 0., "missing": pytest.approx(-.1)}
    assert model.animation_part_opacities() == {"PartBody": 0., "missing": 2.5}
    with pytest.raises(TypeError):
        combined["missing"] = 0.
    model.close()
    assert combined["missing"] == pytest.approx(-.1)


@pytest.mark.parametrize("parameter_count,part_count", [(0, 0), (0, 1), (2, 0)])
def test_virtual_animation_commit_never_indexes_zero_count_native_arrays(parameter_count, part_count):
    model, library, _ = fake_model(parameter_count=parameter_count, part_count=part_count)
    model.register_virtual_ids(("missing",), ("missing",))
    parameters = dict(model.parameter_values()) | {"missing": 3.}
    parts = dict(model.part_opacities()) | {"missing": -.5}
    library.calls.clear()
    assert model.set_animation_frame_values(parameters, parts)
    assert library.calls == ["csmGetParameterValues", "csmGetPartOpacities"]
    assert model.virtual_parameter_values() == {"missing": 3.}
    assert model.virtual_part_opacities() == {"missing": -.5}
    model.close()


@pytest.mark.parametrize("target", ["parameter", "part"])
@pytest.mark.parametrize("invalid", [math.nan, math.inf, True, 1e10])
def test_late_invalid_virtual_frame_preserves_native_virtual_and_evaluated_state(target, invalid):
    model, library, _ = fake_model()
    model.register_virtual_ids(("missing",), ("missing",))
    model.update()
    parameters = dict(model.parameter_values()) | {"missing": 3.}
    parts = dict(model.part_opacities()) | {"missing": -.5}
    (parameters if target == "parameter" else parts)["missing"] = invalid
    library.calls.clear()
    with pytest.raises(NativeCoreError):
        model.set_animation_frame_values(parameters, parts)
    assert not library.calls and model._evaluated and model.generation == 1
    assert tuple(library.values) == (0., 1.) and tuple(library.part_values) == (1.,)
    assert model.virtual_parameter_values() == model.virtual_part_opacities() == {"missing": 0.}
    model.close()


@pytest.mark.parametrize("fault", ["null", "exception"])
def test_second_native_buffer_failure_preserves_complete_virtual_frame(fault):
    model, library, _ = fake_model()
    model.register_virtual_ids(("missing",), ("missing",))
    model.update()
    original_parts = library.part_values
    if fault == "null":
        library.part_values = None
    else:
        def failure(pointer):
            raise RuntimeError("synthetic getter failure")
        library.csmGetPartOpacities.callback = failure
    with pytest.raises((NativeCoreError, RuntimeError)):
        model.set_animation_frame_values({"ParamAngleX": 3., "ParamEyeLOpen": .2, "missing": 4.},
                                         {"PartBody": .5, "missing": -1.})
    assert tuple(library.values) == (0., 1.) and tuple(original_parts) == (1.,)
    assert model.virtual_parameter_values() == model.virtual_part_opacities() == {"missing": 0.}
    assert model._evaluated and model.generation == 1
    model.close()


@pytest.mark.parametrize("operation", ["register", "write"])
def test_caller_mapping_virtual_mutation_is_fenced_before_any_native_getter(operation):
    from collections.abc import Mapping
    model, library, _ = fake_model()
    model.register_virtual_ids(("missing",), ("missing",))
    payload = {"ParamAngleX": 3., "ParamEyeLOpen": .2, "missing": 4.}
    class ReentrantMapping(Mapping):
        def __len__(self):
            return len(payload)
        def __iter__(self):
            if operation == "register":
                model.register_virtual_ids(("new",))
                payload["new"] = 1.
            else:
                model.set_virtual_parameter("missing", 2.)
            return iter(payload)
        def __getitem__(self, name):
            return payload[name]
    library.calls.clear()
    with pytest.raises(NativeCoreError, match="changed"):
        model.set_animation_frame_values(ReentrantMapping(), {"PartBody": .5, "missing": -1.})
    assert not library.calls and tuple(library.values) == (0., 1.)
    model.close()


def test_second_getter_virtual_registration_is_fenced_before_native_or_virtual_commit():
    model, library, _ = fake_model()
    model.register_virtual_ids(("missing",), ("missing",))
    def registering_getter(pointer):
        model.register_virtual_ids(("new",))
        return library.part_values
    library.csmGetPartOpacities.callback = registering_getter
    with pytest.raises(NativeCoreError, match="revision"):
        model.set_animation_frame_values({"ParamAngleX": 3., "ParamEyeLOpen": .2, "missing": 4.},
                                         {"PartBody": .5, "missing": -1.})
    assert tuple(library.values) == (0., 1.) and tuple(library.part_values) == (1.,)
    assert model.virtual_parameter_values() == {"missing": 0., "new": 0.}
    assert model.virtual_part_opacities() == {"missing": 0.}
    model.close()


def test_virtual_frame_caller_length_cannot_close_core_before_mapping_copy():
    from collections.abc import Mapping
    model, library, _ = fake_model()
    model.register_virtual_ids(("missing",), ("missing",))
    class ClosingMapping(Mapping):
        def __len__(self):
            model.close()
            return 3
        def __iter__(self):
            pytest.fail("Closed Core admission must stop before copying caller mappings")
        def __getitem__(self, name):
            pytest.fail("Closed Core admission must stop before reading caller mappings")
    library.calls.clear()
    with pytest.raises(NativeCoreError) as error:
        model.set_animation_frame_values(ClosingMapping(), {"PartBody": .5, "missing": 0.})
    assert error.value.code == "model_closed" and not library.calls


@pytest.mark.parametrize("stage", ["mapping", "number", "parameter_getter", "part_getter"])
def test_first_virtual_registration_during_combined_frame_is_fenced_before_native_commit(stage):
    from collections.abc import Mapping
    model, library, _ = fake_model()
    model.update()
    parameters = {"ParamAngleX": 20., "ParamEyeLOpen": .5}
    if stage == "mapping":
        payload = parameters
        class RegisteringMapping(Mapping):
            def __len__(self):
                return 2
            def __iter__(self):
                return iter(("ParamAngleX", "ParamEyeLOpen"))
            def __getitem__(self, name):
                model.register_virtual_ids(("new",))
                return payload[name]
        parameters = RegisteringMapping()
    elif stage == "number":
        class RegisteringNumber:
            def __float__(self):
                model.register_virtual_ids(("new",))
                return 20.
        parameters["ParamAngleX"] = RegisteringNumber()
    else:
        def registering_getter(pointer):
            model.register_virtual_ids(("new",))
            return library.values if stage == "parameter_getter" else library.part_values
        getter = library.csmGetParameterValues if stage == "parameter_getter" else library.csmGetPartOpacities
        getter.callback = registering_getter
    library.calls.clear()
    with pytest.raises(NativeCoreError, match="registration changed"):
        model.set_animation_frame_values(parameters, {"PartBody": .2})
    assert tuple(library.values) == (0., 1.) and tuple(library.part_values) == (1.,)
    assert model.virtual_parameter_values() == {"new": 0.} and model._evaluated and model.generation == 1
    assert library.calls == ([] if stage in ("mapping", "number") else (
        ["csmGetParameterValues"] if stage == "parameter_getter"
        else ["csmGetParameterValues", "csmGetPartOpacities"]))
    model.close()


def test_virtual_methods_retain_core_thread_and_lifetime_ownership_guards():
    model, _, _ = fake_model()
    model.register_virtual_ids(("missing",), ("missing",))
    operations = (lambda: model.register_virtual_ids(("new",)), model.virtual_parameter_values,
        model.virtual_part_opacities, model.animation_parameter_values, model.animation_part_opacities,
        lambda: model.set_virtual_parameter("missing", 1.),
        lambda: model.set_animation_frame_values({}, {}))
    with ThreadPoolExecutor(max_workers=1) as executor:
        for operation in operations:
            with pytest.raises(NativeCoreError) as error:
                executor.submit(operation).result()
            assert error.value.code == "wrong_thread"
    model.close()
    for operation in operations:
        with pytest.raises(NativeCoreError) as error:
            operation()
        assert error.value.code == "model_closed"


def test_failed_update_invalidates_previous_geometry_without_advancing_generation():
    model, library, _ = fake_model()
    model.update()
    library.update_failure = True
    with pytest.raises(RuntimeError, match="synthetic"):
        model.update()
    assert model.generation == 1
    with pytest.raises(NativeCoreError, match="Evaluate"):
        model.drawables()


def test_close_is_idempotent_and_all_native_operations_reject_closed_models():
    model, library, _ = fake_model()
    model.close()
    library.calls.clear()
    model.close()
    operations = [model.update, model.drawables, model.buffered_drawables,
                  model.parameter_values, model.part_opacities,
                  model.render_orders, lambda: model.set_parameter("ParamAngleX", 1),
                  lambda: model.set_part_opacity("PartBody", 1), lambda: model.parameters,
                  lambda: model.set_frame_values({}, {}),
                  lambda: model.parameter_catalogue, lambda: model.parts, lambda: model.canvas,
                  lambda: model.generation, lambda: model.offscreen_count, model.__enter__]
    for operation in operations:
        with pytest.raises(NativeCoreError) as error:
            operation()
        assert error.value.code == "model_closed"
    assert not library.calls


def test_cross_thread_update_inspection_write_and_close_never_reach_core():
    model, library, _ = fake_model()
    model.update()
    library.calls.clear()
    operations = [model.update, model.drawables, model.buffered_drawables,
                  model.close, model.parameter_values,
                  lambda: model.set_parameter("ParamAngleX", 1),
                  lambda: model.set_part_opacity("PartBody", 1),
                  lambda: model.set_frame_values({}, {})]
    with ThreadPoolExecutor(max_workers=1) as executor:
        for operation in operations:
            with pytest.raises(NativeCoreError) as error:
                executor.submit(operation).result()
            assert error.value.code == "wrong_thread"
    assert not library.calls
    model.close()


def test_recycled_thread_id_cannot_claim_another_threads_model(monkeypatch):
    model, library, _ = fake_model()
    library.calls.clear()
    # The numerical get_ident() value stays unchanged. A different Thread
    # object must still fail ownership, including after a thread ID is reused.
    with monkeypatch.context() as patch:
        patch.setattr(native_core.threading, "current_thread", lambda: object())
        with pytest.raises(NativeCoreError) as error:
            model.update()
        assert error.value.code == "wrong_thread"
        with pytest.raises(NativeCoreError) as error:
            model.close()
        assert error.value.code == "wrong_thread"
    assert not library.calls
    model.close()


def test_context_manager_keeps_resources_until_exit():
    model, _, _ = fake_model()
    with model:
        model.update()
        assert model.drawables()
        assert model._moc_buffer is not None
    with pytest.raises(NativeCoreError, match="closed"):
        model.update()


@pytest.mark.parametrize("overrides", [
    {"parameter_count": -1}, {"parameter_count": 16_385},
    {"part_count": -1}, {"drawable_count": 4_097}, {"offscreen_count": -1},
])
def test_catalogue_counts_are_bounded_before_array_reads(overrides):
    with pytest.raises(NativeCoreError, match="count"):
        fake_model(**overrides)


@pytest.mark.parametrize("attribute,value", [
    ("minimums", math.nan), ("maximums", -40.0), ("defaults", 31.0),
    ("values", math.inf), ("part_values", math.nan),
])
def test_bad_parameter_ranges_and_nonfinite_readbacks_fail_before_update(attribute, value):
    def corrupt(library):
        getattr(library, attribute)[0] = value
    with pytest.raises(NativeCoreError):
        fake_model(before_catalogue=corrupt)


@pytest.mark.parametrize("canvas", [
    (0, 200, 100, 100, 100), (200, 200, math.nan, 100, 100),
    (200, 200, 100, 100, 0), (200, math.inf, 100, 100, 100),
])
def test_invalid_canvas_is_rejected(canvas):
    with pytest.raises(NativeCoreError):
        fake_model(canvas_values=canvas)


def test_null_out_of_owned_range_and_duplicate_id_pointers_are_rejected():
    for value in (None, 1):
        def corrupt(library, value=value):
            library.parameter_ids[0] = value
        with pytest.raises(NativeCoreError, match="pointer"):
            fake_model(before_catalogue=corrupt)
    def duplicate(library):
        library.parameter_ids[1] = library.parameter_ids[0]
    with pytest.raises(NativeCoreError, match="unique"):
        fake_model(before_catalogue=duplicate)


def test_id_scan_is_bounded_and_utf8_is_validated():
    def invalid_utf8(library):
        ctypes.memmove(library.parameter_ids[0], b"\xff\0", 2)
    with pytest.raises(NativeCoreError, match="UTF-8"):
        fake_model(before_catalogue=invalid_utf8)
    library = FakeDll()
    core = NativeCore.from_library(library, limits=CoreLimits(max_id_bytes=4))
    with pytest.raises(NativeCoreError, match="too long"):
        core.create_model(b"MOC3")


@pytest.mark.parametrize("attribute,value,error", [
    ("vertex_counts", -1, "count"), ("vertex_counts", 65_537, "count"),
    ("index_counts", 4, "multiples"), ("index_counts", 1_048_577, "count"),
    ("mask_counts", 65_537, "count"), ("opacities", math.nan, "finite"),
    ("opacities", 2.0, "opacity"), ("textures", -1, "texture"),
    ("orders", 9, "permutation"), ("vertices", None, "null pointer"),
    ("indices", 8, "owned"), ("vertices", 1, "aligned"),
])
@pytest.mark.parametrize("reader", ["drawables", "buffered_drawables"])
def test_geometry_counts_opacity_orders_and_pointers_are_guarded(attribute, value, error, reader):
    model, library, _ = fake_model()
    model.update()
    getattr(library, attribute)[0] = value
    with pytest.raises(NativeCoreError, match=error):
        getattr(model, reader)()


@pytest.mark.parametrize("raw,expected", [(1.0 + 2**-23, 1.0), (-2**-23, 0.0),
    (1.0 + 6 * 2**-23, 1.0), (1.0 + 8 * 2**-23, 1.0), (-8 * 2**-23, 0.0)])
def test_observed_float32_opacity_roundoff_is_normalized_in_copied_snapshot(raw, expected):
    model, library, _ = fake_model()
    model.update()
    library.opacities[0] = raw
    assert model.drawables()[0].opacity == expected
    assert library.opacities[0] == raw  # Native storage is never rewritten.
    model.close()


@pytest.mark.parametrize("raw", [1.0 + 9 * 2**-23, -8 * 2**-23 - 2**-43,
    math.inf, -math.inf])
def test_opacity_outside_eight_ulp_margin_remains_a_contract_failure(raw):
    model, library, _ = fake_model()
    model.update()
    library.opacities[0] = raw
    with pytest.raises(NativeCoreError):
        model.drawables()
    model.close()


def test_triangle_indices_masks_and_vertex_uv_finiteness_are_checked():
    model, library, _ = fake_model()
    model.update()
    library.index_data[0] = 3
    with pytest.raises(NativeCoreError, match="existing vertices"):
        model.drawables()
    library.index_data[0] = 0
    library.mask_counts[0] = 1
    library.masks[0] = ctypes.addressof(library.mask_data)
    library.mask_data[0] = -1
    with pytest.raises(NativeCoreError, match="existing drawables"):
        model.drawables()
    library.mask_data[0] = 1
    assert model.drawables()[0].masks == (1,)
    library.vertex_data[0].X = math.inf
    with pytest.raises(NativeCoreError, match="finite"):
        model.drawables()
    library.vertex_data[0].X = 0.0
    library.uv_data[0].Y = math.nan
    with pytest.raises(NativeCoreError, match="finite"):
        model.drawables()


def large_copied_model(count=32_768):
    model, library, core = fake_model(model_size=1_048_576)
    arena = Arena(model._model_buffer.address, model._model_buffer.size)
    arena.offset = 4096
    coordinates = [(index / count, -index / count) for index in range(count)]
    library.vertex_data = arena.array(_CsmVector2, coordinates)
    library.uv_data = arena.array(_CsmVector2, coordinates)
    library.vertex_counts[0] = count
    library.vertices[0] = ctypes.addressof(library.vertex_data)
    library.uvs[0] = ctypes.addressof(library.uv_data)
    model.update()
    return model, library, core


@pytest.mark.parametrize("attribute", ["vertex_data", "uv_data"])
@pytest.mark.parametrize("component", ["X", "Y"])
@pytest.mark.parametrize("invalid", [math.nan, math.inf, -math.inf])
@pytest.mark.parametrize("reader", ["drawables", "buffered_drawables"])
def test_bulk_copy_rejects_late_nonfinite_geometry_after_a_prior_valid_copy(attribute, component, invalid,
                                                                        reader):
    model, library, _ = large_copied_model()
    previous = getattr(model, reader)()[0]
    assert is_native_drawable_copy(previous)
    setattr(getattr(library, attribute)[-1], component, invalid)
    with pytest.raises(NativeCoreError, match="finite"):
        getattr(model, reader)()
    assert math.isfinite(previous.vertices[-1][0]) and math.isfinite(previous.uvs[-1][1])
    model.close()


def test_bulk_copy_remains_detached_and_rechecks_changed_uvs_and_indices_each_call():
    model, library, _ = large_copied_model()
    first = model.drawables()[0]
    original = first.uvs[-1]
    assert type(first.vertices) is tuple and type(first.vertices[-1]) is tuple
    assert all(type(value) is float for value in first.vertices[-1])
    assert all(type(value) is int for value in first.indices)
    library.uv_data[-1].Y = .25
    second = model.drawables()[0]
    assert second.uvs[-1] == (original[0], .25)
    assert first.uvs[-1] == original
    library.index_data[2] = len(first.vertices)
    with pytest.raises(NativeCoreError, match="existing vertices"):
        model.drawables()
    model.close()
    assert first.uvs[-1] == original and is_native_drawable_copy(first)


def populate_second_geometry(library):
    library.vertex_counts[1] = 3
    library.index_counts[1] = 3
    library.mask_counts[1] = 1
    library.vertices[1] = ctypes.addressof(library.vertex_data)
    library.uvs[1] = ctypes.addressof(library.uv_data)
    library.indices[1] = ctypes.addressof(library.index_data)
    library.masks[1] = ctypes.addressof(library.mask_data)


@pytest.mark.parametrize("attribute", ["vertex_counts", "index_counts", "mask_counts"])
@pytest.mark.parametrize("reader", ["drawables", "buffered_drawables"])
def test_batched_copy_rejects_late_invalid_count_before_any_geometry_read(attribute, monkeypatch, reader):
    model, library, _ = fake_model()
    model.update()
    populate_second_geometry(library)
    getattr(library, attribute)[1] = -1
    def forbidden(*args):
        pytest.fail("Geometry was read before all counts were admitted")
    monkeypatch.setattr(native_core.ctypes, "string_at", forbidden)
    with pytest.raises(NativeCoreError, match="count"):
        getattr(model, reader)()
    model.close()


@pytest.mark.parametrize("attribute", ["vertices", "uvs", "indices", "masks"])
@pytest.mark.parametrize("invalid,error", [(None, "null"), (1, "aligned"), (4, "owned"),
    ((1 << (ctypes.sizeof(ctypes.c_void_p) * 8)) - 4, "owned")])
@pytest.mark.parametrize("reader", ["drawables", "buffered_drawables"])
def test_batched_copy_admits_every_full_span_before_any_geometry_read(attribute, invalid, error,
                                                                    monkeypatch, reader):
    model, library, _ = fake_model()
    model.update()
    populate_second_geometry(library)
    getattr(library, attribute)[1] = invalid
    def forbidden(*args):
        pytest.fail("Geometry was read before every span was admitted")
    monkeypatch.setattr(native_core.ctypes, "string_at", forbidden)
    with pytest.raises(NativeCoreError, match=error):
        getattr(model, reader)()
    model.close()


@pytest.mark.parametrize("reader", ["drawables", "buffered_drawables"])
def test_batched_copy_widens_large_count_sums_before_aggregate_admission(monkeypatch, reader):
    model, library, core = fake_model()
    model.update()
    core.limits = CoreLimits(max_indices_per_drawable=2**31 - 1,
                             max_total_indices=2**31 - 1)
    library.index_counts[:] = [2**31 - 2] * 2
    def forbidden(*args):
        pytest.fail("Geometry was read after overflowing count arithmetic")
    monkeypatch.setattr(native_core.ctypes, "string_at", forbidden)
    with pytest.raises(NativeCoreError, match="aggregate"):
        getattr(model, reader)()
    library.index_counts[1] = 0
    with pytest.raises(NativeCoreError, match="owned"):
        getattr(model, reader)()
    model.close()


@pytest.mark.parametrize("reader", ["drawables", "buffered_drawables"])
def test_batched_copy_accepts_exact_owner_end_and_rejects_cross_owner_spans(reader):
    model, library, _ = fake_model()
    model.update()
    end = model._model_buffer.address + model._model_buffer.size
    copied_type = _CsmVector2 * 3
    at_end = copied_type.from_address(end - ctypes.sizeof(copied_type))
    at_end[:] = [_CsmVector2(.25, -.25), _CsmVector2(.5, -.5), _CsmVector2(.75, -.75)]
    library.vertices[0] = ctypes.addressof(at_end)
    assert getattr(model, reader)()[0].vertices == ((.25, -.25), (.5, -.5), (.75, -.75))
    library.vertices[0] = end
    with pytest.raises(NativeCoreError, match="owned"):
        getattr(model, reader)()
    library.vertices[0] = model._moc_buffer.address + model._moc_buffer.size - 4
    with pytest.raises(NativeCoreError, match="owned"):
        getattr(model, reader)()
    model.close()


@pytest.mark.parametrize("reader", ["drawables", "buffered_drawables"])
def test_batched_zero_geometry_ignores_bogus_pointers_without_reading(monkeypatch, reader):
    model, library, _ = fake_model()
    model.update()
    library.vertex_counts[:] = [0, 0]
    library.index_counts[:] = [0, 0]
    for attribute in ("vertices", "uvs", "indices", "masks"):
        getattr(library, attribute)[:] = [1, (1 << (ctypes.sizeof(ctypes.c_void_p) * 8)) - 1]
    def forbidden(*args):
        pytest.fail("Zero-length geometry pointer was dereferenced")
    monkeypatch.setattr(native_core.ctypes, "string_at", forbidden)
    for drawable in getattr(model, reader)():
        assert drawable.vertices == drawable.uvs == drawable.indices == drawable.masks == ()
        assert native_drawable_buffers(drawable) == (b"", b"", b"", b"")
    model.close()


@pytest.mark.parametrize("reader", ["drawables", "buffered_drawables"])
def test_batched_empty_drawable_catalogue_returns_detached_empty_snapshot(reader):
    model, _, _ = fake_model(drawable_count=0)
    model.update()
    assert getattr(model, reader)() == ()
    model.close()


def test_batched_reuse_requires_fresh_equal_bytes_and_only_reconverts_changed_stream():
    model, library, _ = fake_model()
    model.update()
    first = model.drawables()[0]
    unchanged = model.drawables()[0]
    fields = ("vertices", "uvs", "indices", "masks")
    assert all(getattr(first, field) is getattr(unchanged, field) for field in fields)
    library.vertex_data[0].X = .25
    changed = model.drawables()[0]
    assert changed.vertices is not first.vertices and changed.vertices[0] == (.25, 0.)
    assert all(getattr(first, field) is getattr(changed, field) for field in fields[1:])
    assert first.vertices[0] == (0., 0.)
    model.close()


def test_mutated_earlier_dto_cannot_poison_private_geometry_reuse_candidates():
    model, _, _ = fake_model()
    model.update()
    first = model.drawables()[0]
    original = first.vertices
    object.__setattr__(first, "vertices", ((math.nan, 0.),))
    copied = model.drawables()[0]
    assert copied.vertices is original and copied.vertices[0] == (0., 0.)
    assert native_drawable_buffers(first) is None and native_drawable_buffers(copied) is not None
    model.close()


def test_unchanged_cached_index_bytes_revalidate_against_new_drawable_vertex_count():
    model, library, _ = fake_model()
    model.update()
    first = model.drawables()[0]
    previous_cache = model._geometry_copy_cache
    library.vertex_counts[0] = 2
    with pytest.raises(NativeCoreError, match="existing vertices"):
        model.drawables()
    assert model._geometry_copy_cache is previous_cache
    library.vertex_counts[0] = 3
    restored = model.drawables()[0]
    assert restored.vertices is first.vertices and restored.indices is first.indices
    model.close()


def test_late_scalar_failure_does_not_advance_geometry_reuse_cache():
    model, library, _ = fake_model()
    model.update()
    first = model.drawables()[0]
    previous_cache = model._geometry_copy_cache
    library.vertex_data[0].X = .25
    library.opacities[1] = math.nan
    with pytest.raises(NativeCoreError, match="finite"):
        model.drawables()
    assert model._geometry_copy_cache is previous_cache
    library.vertex_data[0].X = 0.
    library.opacities[1] = 0.
    assert model.drawables()[0].vertices is first.vertices
    model.close()


def test_copy_failure_keeps_last_admitted_cache_available_for_recovery(monkeypatch):
    model, library, _ = fake_model()
    model.update()
    first = model.drawables()[0]
    previous_cache = model._geometry_copy_cache
    library.vertex_data[0].X = .25
    original_read = native_core.ctypes.string_at
    calls = 0
    def failure(*args):
        nonlocal calls
        calls += 1
        if calls == 3:
            raise RuntimeError("synthetic geometry copy failure")
        return original_read(*args)
    with monkeypatch.context() as patch:
        patch.setattr(native_core.ctypes, "string_at", failure)
        with pytest.raises(RuntimeError, match="synthetic geometry copy"):
            model.drawables()
    assert model._geometry_copy_cache is previous_cache
    library.vertex_data[0].X = 0.
    assert model.drawables()[0].vertices is first.vertices
    model.close()


@pytest.mark.parametrize("reader", ["drawables", "buffered_drawables"])
def test_reentrant_core_update_during_copy_rejects_mixed_generation_and_preserves_cache(monkeypatch, reader):
    model, library, _ = fake_model()
    model.update()
    model.drawables()
    previous_cache = model._geometry_copy_cache
    original_read = native_core.ctypes.string_at
    calls = 0
    def update_during_copy(*args):
        nonlocal calls
        calls += 1
        if calls == 2:
            model.set_parameter("ParamAngleX", 15.)
            model.update()
        return original_read(*args)
    with monkeypatch.context() as patch:
        patch.setattr(native_core.ctypes, "string_at", update_during_copy)
        with pytest.raises(NativeCoreError, match="generation changed"):
            getattr(model, reader)()
    assert model._geometry_copy_cache is previous_cache and model.generation == 2
    assert model.drawables()[0].vertices[1] == (1.5, 0.)
    model.close()


@pytest.mark.parametrize("operation,item_type,count,getter", [
    ("parameter_values", ctypes.c_float, 2, "csmGetParameterValues"),
    ("part_opacities", ctypes.c_float, 1, "csmGetPartOpacities"),
    ("drawables", ctypes.c_ubyte, 2, "csmGetDrawableConstantFlags"),
])
def test_reentrant_from_address_close_keeps_owner_alive_and_prevents_later_native_access(
        operation, item_type, count, getter, monkeypatch):
    model, library, _ = fake_model()
    model.update()
    owner = weakref.ref(model._model_buffer)
    array_type = item_type * count
    original = array_type.from_address
    def closing_from_address(address):
        values = original(address)
        model.close()
        assert owner() is not None
        return values
    monkeypatch.setattr(array_type, "from_address", staticmethod(closing_from_address))
    library.calls.clear()
    with pytest.raises(NativeCoreError) as error:
        getattr(model, operation)()
    assert error.value.code == "model_closed" and library.calls == [getter]


def test_bulk_coordinate_copy_preserves_float32_values_and_negative_zero():
    model, library, _ = fake_model()
    model.update()
    library.vertex_data[0].X = -.0
    library.vertex_data[0].Y = .1
    copied = model.drawables()[0].vertices[0]
    assert copied == (-.0, float(ctypes.c_float(.1).value))
    assert math.copysign(1., copied[0]) == -1.
    model.close()


def test_native_buffers_are_exact_packed_little_endian_bytes_detached_from_native_storage():
    model, library, _ = fake_model()
    model.update()
    library.vertex_data[0] = _CsmVector2(-.0, .1)
    library.uv_data[0] = _CsmVector2(.125, -.0)
    library.mask_counts[0] = 3
    library.masks[0] = ctypes.addressof(library.mask_data)
    copied, empty = model.drawables()
    buffers = native_drawable_buffers(copied)
    assert type(buffers) is tuple and len(buffers) == 4
    assert all(type(buffer) is bytes for buffer in buffers)
    assert buffers == (
        b"".join(struct.pack("<ff", *point) for point in copied.vertices),
        b"".join(struct.pack("<ff", *point) for point in copied.uvs),
        struct.pack("<3H", 0, 1, 2), struct.pack("<3i", 1, 1, 1))
    assert tuple(map(len, buffers)) == (24, 24, 6, 12)
    assert native_drawable_buffers(empty) == (b"", b"", b"", b"")
    library.vertex_data[0].X = .5
    library.uv_data[0].Y = .75
    library.index_data[0] = 2
    library.mask_data[0] = 0
    newer = native_drawable_buffers(model.drawables()[0])
    assert all(previous != current for previous, current in zip(buffers, newer))
    model.close()
    assert native_drawable_buffers(copied) is buffers
    assert struct.unpack("<f", buffers[0][:4])[0] == -.0
    assert math.copysign(1., struct.unpack("<f", buffers[0][:4])[0]) == -1.


def test_packed_copies_convert_padded_big_endian_source_views_to_canonical_bytes(monkeypatch):
    vectors_dtype = np.dtype({"names": ["X", "Y"], "formats": [">f4", ">f4"],
                              "offsets": [0, 8], "itemsize": 16})
    vectors = np.array([(-.0, .1), (.125, -.25)], dtype=vectors_dtype)
    monkeypatch.setattr(native_core, "_VECTOR2_DTYPE", vectors_dtype)
    copied, packed = native_core._copy_vectors(vectors, "Synthetic", with_bytes=True)
    expected = ((-.0, float(ctypes.c_float(.1).value)), (.125, -.25))
    assert copied == expected and math.copysign(1., copied[0][0]) == -1.
    assert packed == b"".join(struct.pack("<ff", *point) for point in expected)
    assert len(packed) == 16
    for signed, dtype, attribute, format in (
            (False, ">u2", "_INDEX_DTYPE", "<3H"),
            (True, ">i4", "_MASK_DTYPE", "<3i")):
        references = np.array([1, 0, 1], dtype=dtype)
        monkeypatch.setattr(native_core, attribute, np.dtype(dtype))
        copied, packed = native_core._copy_references(references, 2, "Synthetic",
                                                     signed=signed, with_bytes=True)
        assert copied == (1, 0, 1) and packed == struct.pack(format, *copied)


def test_buffered_snapshot_matches_eager_values_and_decodes_accurately_after_disposal():
    model, library, _ = fake_model()
    model.update()
    library.vertex_data[0] = _CsmVector2(-.0, .1)
    library.uv_data[0] = _CsmVector2(.125, -.0)
    library.index_data[:] = [2, 1, 0]
    library.mask_counts[0] = 3
    library.masks[0] = ctypes.addressof(library.mask_data)
    eager = model.drawables()
    buffered = model.buffered_drawables()
    for plain, packed in zip(eager, buffered):
        assert type(plain) is DrawableSnapshot and type(packed) is BufferedDrawableSnapshot
        assert native_drawable_layout(packed) == native_drawable_layout(plain)
        assert native_drawable_buffers(packed) is packed.buffers
        assert not any(name in vars(packed) for name in ("vertices", "uvs", "indices"))
        for field in ("index", "id", "texture_index", "constant_flags", "dynamic_flags", "opacity",
                      "render_order", "masks", "blend_mode", "multiply_color", "screen_color",
                      "parent_part_index", "visible", "color_blend_type", "alpha_blend_type"):
            assert getattr(packed, field) == getattr(plain, field)
        assert type(packed.vertex_count) is type(packed.index_count) is int
        with pytest.raises(FrozenInstanceError):
            packed.vertex_count = 0
    model.close()
    for plain, packed in zip(eager, buffered):
        assert packed.vertices == plain.vertices and packed.uvs == plain.uvs
        assert packed.indices == plain.indices
        assert type(packed.vertices) is tuple and type(packed.indices) is tuple
        assert all(type(point) is tuple and all(type(value) is float for value in point)
                   for point in packed.vertices + packed.uvs)
        assert all(type(value) is int for value in packed.indices + packed.masks)
        assert is_native_drawable_copy(packed)
    assert math.copysign(1., buffered[0].vertices[0][0]) == -1.
    assert math.copysign(1., buffered[0].uvs[0][1]) == -1.


def test_buffered_snapshot_and_layout_skip_vector_index_conversion_and_lazy_decoding(monkeypatch):
    model, _, _ = fake_model()
    model.update()
    original = native_core._reuse_copied_sequences
    def masks_only(buffers, dtype, previous):
        if dtype != native_core._PACKED_MASK_DTYPE:
            pytest.fail("Buffered admission materialized vector or index tuples")
        return original(buffers, dtype, previous)
    def forbidden(_):
        pytest.fail("Trusted buffered layout accessed a lazy geometry property")
    monkeypatch.setattr(native_core, "_reuse_copied_sequences", masks_only)
    for field in ("vertices", "uvs", "indices"):
        monkeypatch.setattr(BufferedDrawableSnapshot, field, property(forbidden))
    frame = model.buffered_drawables()
    for drawable, expected in zip(frame, ((3, 3), (0, 0))):
        layout = native_drawable_layout(drawable)
        assert layout[:2] == expected and layout[2] == drawable.masks
        assert layout[3] is drawable.buffers and is_native_drawable_copy(drawable)
    model.close()


def test_buffered_and_eager_calls_keep_tuple_cache_candidates_separate_and_current():
    model, library, _ = fake_model()
    model.update()
    first = model.drawables()[0]
    previous_cache = model._geometry_copy_cache
    buffered = model.buffered_drawables()[0]
    assert all(model._geometry_copy_cache[index] is previous_cache[index] for index in range(3))
    assert buffered.vertices == first.vertices and buffered.indices == first.indices
    unchanged = model.drawables()[0]
    assert unchanged.vertices is first.vertices and unchanged.uvs is first.uvs
    assert unchanged.indices is first.indices
    library.vertex_data[0].X = .25
    library.uv_data[0].Y = .5
    library.index_data[0] = 2
    newer_buffered = model.buffered_drawables()[0]
    current = model.drawables()[0]
    assert current.vertices == newer_buffered.vertices and current.vertices[0] == (.25, 0.)
    assert current.uvs == newer_buffered.uvs and current.uvs[0] == (0., .5)
    assert current.indices == newer_buffered.indices and current.indices[0] == 2
    assert all(type(value) is tuple for value in (current.vertices, current.uvs, current.indices))
    assert first.vertices[0] == (0., 0.) and buffered.vertices == first.vertices
    model.close()


def test_buffered_proof_survives_lazy_reads_but_not_replace_deepcopy_or_foreign_construction():
    model, _, _ = fake_model()
    model.update()
    snapshot = model.buffered_drawables()[0]
    layout = native_drawable_layout(snapshot)
    assert snapshot.vertices and snapshot.uvs and snapshot.indices
    assert native_drawable_layout(snapshot) == layout and is_native_drawable_copy(snapshot)
    for foreign in (replace(snapshot), deepcopy(snapshot), BufferedDrawableSnapshot(
            **{field: getattr(snapshot, field) for field in native_core._BUFFERED_NATIVE_COPY_FIELDS})):
        assert foreign == snapshot and native_drawable_layout(foreign) is None
        assert native_drawable_buffers(foreign) is None and not is_native_drawable_copy(foreign)
    class DerivedSnapshot(BufferedDrawableSnapshot):
        pass
    derived = DerivedSnapshot(**{field: getattr(snapshot, field)
                                for field in native_core._BUFFERED_NATIVE_COPY_FIELDS})
    object.__setattr__(derived, "_admission", snapshot._admission)
    assert native_drawable_layout(derived) is None
    model.close()


@pytest.mark.parametrize("field,changed", [
    ("vertex_count", True), ("vertex_count", 0), ("index_count", 4),
    ("masks", (-1,)), ("buffers", (b"", b"", b"", b"")),
    ("opacity", math.nan), ("texture_index", True), ("render_order", 2), ("id", "changed"),
    ("multiply_color", (math.nan, 1., 1., 1.)), ("parent_part_index", 1),
])
def test_buffered_proof_detects_every_changed_stored_layout_or_scalar_field(field, changed):
    model, _, _ = fake_model()
    model.update()
    snapshot = model.buffered_drawables()[0]
    object.__setattr__(snapshot, field, changed)
    assert native_drawable_layout(snapshot) is None and native_drawable_buffers(snapshot) is None
    assert not is_native_drawable_copy(snapshot)
    model.close()


def test_buffered_proof_detects_deleted_default_fields_and_replaced_proof_buffer_tuple():
    model, _, _ = fake_model()
    model.update()
    snapshot = model.buffered_drawables()[1]
    object.__delattr__(snapshot, "parent_part_index")
    assert snapshot.parent_part_index == -1  # The dataclass default is still visible.
    assert native_drawable_layout(snapshot) is None
    snapshot = model.buffered_drawables()[0]
    token, original, buffers = snapshot._admission
    clone = tuple(value for value in buffers)
    assert clone == buffers and clone is not buffers
    object.__setattr__(snapshot, "_admission", (token, original, clone))
    assert native_drawable_layout(snapshot) is None
    model.close()


def test_buffered_admission_revalidates_unchanged_index_bytes_against_new_counts_and_late_scalars():
    model, library, _ = fake_model()
    model.update()
    previous = model.buffered_drawables()
    cache = model._geometry_copy_cache
    library.vertex_counts[0] = 2
    with pytest.raises(NativeCoreError, match="existing vertices"):
        model.buffered_drawables()
    assert model._geometry_copy_cache is cache
    library.vertex_counts[0] = 3
    library.vertex_data[0].X = .25
    library.opacities[1] = math.nan
    with pytest.raises(NativeCoreError, match="finite"):
        model.buffered_drawables()
    assert model._geometry_copy_cache is cache
    library.opacities[1] = 0.
    current = model.buffered_drawables()
    assert current[0].vertices[0] == (.25, 0.) and previous[0].vertices[0] == (0., 0.)
    assert native_drawable_layout(current[0])[:2] == (3, 3)
    model.close()


def test_animation_buffered_opt_in_keeps_single_update_and_current_native_readback():
    model, library, _ = fake_model()
    controller = AnimationController(model)
    library.calls.clear()
    assert controller.enable_buffered_drawables() and not library.calls
    frame = controller.evaluate(.1, .1, offsets={"ParamAngleX": 15.},
                                part_overrides={"PartBody": .5})
    assert type(frame.drawables[0]) is BufferedDrawableSnapshot
    assert native_drawable_layout(frame.drawables[0])[:2] == (3, 3)
    assert frame.drawables[0].vertices[1] == (1.5, 0.)
    assert frame.drawables[0].opacity == .5
    assert frame.parameters == {"ParamAngleX": 15., "ParamEyeLOpen": 1.}
    assert frame.part_opacities == {"PartBody": .5}
    assert frame.generation == 1 and library.calls.count("csmUpdateModel") == 1
    assert library.calls.count("csmGetParameterValues") == 2
    assert library.calls.count("csmGetPartOpacities") == 2
    model.close()


def test_native_copy_provenance_does_not_survive_replace_deepcopy_or_foreign_construction():
    model, _, _ = fake_model()
    model.update()
    snapshot = model.drawables()[0]
    assert is_native_drawable_copy(snapshot)
    assert not is_native_drawable_copy(replace(snapshot))
    assert not is_native_drawable_copy(deepcopy(snapshot))
    assert native_drawable_buffers(replace(snapshot)) is None
    assert native_drawable_buffers(deepcopy(snapshot)) is None
    foreign = DrawableSnapshot(snapshot.index, snapshot.id, snapshot.texture_index,
        snapshot.constant_flags, snapshot.dynamic_flags, snapshot.opacity,
        snapshot.render_order, snapshot.vertices, snapshot.uvs, snapshot.indices, snapshot.masks,
        snapshot.blend_mode, snapshot.multiply_color, snapshot.screen_color,
        snapshot.parent_part_index)
    assert foreign == snapshot and not is_native_drawable_copy(foreign)
    assert native_drawable_buffers(foreign) is None
    model.close()


@pytest.mark.parametrize(("field", "changed"), [
    ("vertices", ((math.nan, 0.),)), ("uvs", ((1., math.inf),)),
    ("indices", (65_535,)), ("masks", (-1,)),
    ("multiply_color", (math.nan, 1., 1., 1.)), ("screen_color", (0., 0., 0., math.inf)),
    ("opacity", math.nan), ("texture_index", True), ("render_order", 2), ("id", "changed"),
])
def test_native_copy_provenance_detects_deliberate_frozen_field_mutation(field, changed):
    model, _, _ = fake_model()
    model.update()
    snapshot = model.drawables()[0]
    assert is_native_drawable_copy(snapshot)
    object.__setattr__(snapshot, field, changed)
    assert not is_native_drawable_copy(snapshot)
    assert native_drawable_buffers(snapshot) is None
    model.close()


def test_native_copy_provenance_rejects_a_deliberately_removed_required_field():
    model, _, _ = fake_model()
    model.update()
    snapshot = model.drawables()[0]
    object.__delattr__(snapshot, "vertices")
    assert not is_native_drawable_copy(snapshot)
    assert native_drawable_buffers(snapshot) is None
    model.close()


@pytest.mark.parametrize("changed", [(b"",) * 3, [b""] * 4,
    (bytearray(), b"", b"", b""), (memoryview(b""), b"", b"", b"")])
def test_native_buffer_provenance_rejects_noncanonical_buffer_containers(changed):
    model, _, _ = fake_model()
    model.update()
    snapshot = model.drawables()[0]
    token, fields, _ = snapshot._admission
    object.__setattr__(snapshot, "_admission", (token, fields, changed))
    assert not is_native_drawable_copy(snapshot) and native_drawable_buffers(snapshot) is None
    model.close()


def test_raw_mask_count_may_exceed_drawable_count_with_repeated_valid_references():
    model, library, _ = fake_model()
    model.update()
    library.mask_counts[0] = 3
    library.masks[0] = ctypes.addressof(library.mask_data)
    assert model.drawables()[0].masks == (1, 1, 1)


def test_raw_mask_count_above_configured_budget_is_rejected_before_pointer_read():
    library = FakeDll()
    core = NativeCore.from_library(library, limits=CoreLimits(max_total_masks=3))
    model = core.create_model(b"MOC3")
    model.update()
    library.mask_counts[0] = 4
    library.masks[0] = 1
    with pytest.raises(NativeCoreError, match="Mask count"):
        model.drawables()


@pytest.mark.parametrize("limits", [
    CoreLimits(max_total_vertices=2), CoreLimits(max_total_indices=2),
])
def test_geometry_aggregate_budget_is_enforced(limits):
    library = FakeDll()
    core = NativeCore.from_library(library, limits=limits)
    model = core.create_model(b"MOC3")
    model.update()
    with pytest.raises(NativeCoreError, match="aggregate"):
        model.drawables()


@pytest.mark.parametrize("limits", [
    CoreLimits(max_total_vertices=5), CoreLimits(max_total_indices=5),
    CoreLimits(max_total_masks=1),
])
def test_aggregate_geometry_budget_counts_all_drawables_and_masks(limits):
    library = FakeDll()
    core = NativeCore.from_library(library, limits=limits)
    model = core.create_model(b"MOC3")
    model.update()
    library.vertex_counts[1] = 3
    library.index_counts[1] = 3
    library.vertices[1] = library.vertices[0]
    library.uvs[1] = library.uvs[0]
    library.indices[1] = library.indices[0]
    library.mask_counts[:] = [1, 1]
    library.masks[:] = [ctypes.addressof(library.mask_data)] * 2
    with pytest.raises(NativeCoreError, match="aggregate"):
        model.drawables()


def test_getter_array_must_fit_its_complete_owned_span_before_reading():
    model, library, _ = fake_model()
    end = model._model_buffer.address + model._model_buffer.size
    # One float fits at this address; the two-parameter getter span does not.
    library.values = ctypes.c_void_p(end - ctypes.sizeof(ctypes.c_float))
    with pytest.raises(NativeCoreError, match="owned"):
        model.parameter_values()


@pytest.mark.parametrize("attribute,item_size", [
    ("vertices", ctypes.sizeof(_CsmVector2)), ("uvs", ctypes.sizeof(_CsmVector2)),
    ("indices", ctypes.sizeof(ctypes.c_ushort)),
])
def test_nested_geometry_rows_must_fit_their_complete_owned_span(attribute, item_size):
    model, library, _ = fake_model()
    model.update()
    end = model._model_buffer.address + model._model_buffer.size
    getattr(library, attribute)[0] = end - item_size
    with pytest.raises(NativeCoreError, match="owned"):
        model.drawables()


def test_moc_backed_id_storage_remains_valid_for_the_model_lifetime():
    def move_id_to_moc(library):
        address = ctypes.cast(library._selected_moc, ctypes.c_void_p).value + 64
        name = b"ParamAngleX\0"
        ctypes.memmove(address, name, len(name))
        library.parameter_ids[0] = address
    library = FakeDll(before_catalogue=move_id_to_moc)
    original_initialize = library.csmInitializeModelInPlace.callback
    def capture_moc(moc, pointer, size):
        library._selected_moc = moc
        return original_initialize(moc, pointer, size)
    library.csmInitializeModelInPlace.callback = capture_moc
    core = NativeCore.from_library(library)
    model = core.create_model(b"MOC3" + b"\0" * 124)
    assert model.parameters[0].id == "ParamAngleX"
    model.update()
    assert model.drawables()


def test_modern_render_orders_cover_drawables_then_offscreens():
    model, _, _ = fake_model(offscreen_count=1)
    model.update()
    assert model.offscreen_count == 1
    assert model.render_orders() == (1, 0, 2)
    assert [drawable.render_order for drawable in model.drawables()] == [1, 0]


def test_zero_count_catalogues_and_geometry_do_not_read_any_returned_pointer():
    model, library, _ = fake_model(parameter_count=0, part_count=0, drawable_count=0)
    model.update()
    for attribute in ("values", "part_values", "flags", "dynamic", "textures", "opacities",
                      "vertex_counts", "index_counts", "mask_counts", "vertices", "uvs",
                      "indices", "masks", "orders", "blend_modes", "multiply_colors",
                      "screen_colors", "drawable_parents"):
        setattr(library, attribute, ctypes.c_void_p(1))
    assert model.parameter_values() == {}
    assert model.part_opacities() == {}
    assert model.drawables() == ()
    assert model.render_orders() == ()


def test_snapshot_default_render_semantics_preserve_existing_fixture_constructor():
    snapshot = DrawableSnapshot(0, "mesh", 0, 0, 1, 1.0, 0, (), (), (), ())
    assert snapshot.blend_mode == 0
    assert snapshot.multiply_color == (1.0, 1.0, 1.0, 1.0)
    assert snapshot.screen_color == (0.0, 0.0, 0.0, 1.0)
    assert snapshot.parent_part_index == -1


def test_copied_blend_colors_flags_and_parent_state_survive_native_mutation_and_close():
    model, library, _ = fake_model()
    model.update()
    library.blend_modes[0] = int(ColorBlendType.ADD_COMPATIBLE)
    library.multiply_colors[0] = _CsmVector4(0.5, 0.25, 0.75, 1.0)
    library.screen_colors[0] = _CsmVector4(0.25, 0.5, 0.0, 1.0)
    library.flags[0] = int(DrawableFlags.BLEND_ADDITIVE | DrawableFlags.DOUBLE_SIDED
                           | DrawableFlags.INVERTED_MASK)
    library.dynamic[0] = int(DynamicDrawableFlags.VISIBLE | DynamicDrawableFlags.BLEND_COLOR_CHANGED)
    snapshot = model.drawables()[0]
    assert snapshot.multiply_color == (0.5, 0.25, 0.75, 1.0)
    assert snapshot.screen_color == (0.25, 0.5, 0.0, 1.0)
    assert snapshot.parent_part_index == 0
    assert snapshot.color_blend_type == int(ColorBlendType.ADD_COMPATIBLE)
    assert snapshot.alpha_blend_type == int(AlphaBlendType.OVER)
    assert snapshot.dynamic_flags & DynamicDrawableFlags.BLEND_COLOR_CHANGED
    assert snapshot.constant_flags & DrawableFlags.INVERTED_MASK
    library.blend_modes[0] = int(ColorBlendType.NORMAL)
    library.multiply_colors[0].X = 1.0
    library.screen_colors[0].X = 0.0
    library.drawable_parents[0] = -1
    model.close()
    assert snapshot.color_blend_type == int(ColorBlendType.ADD_COMPATIBLE)
    assert snapshot.multiply_color[0] == 0.5
    assert snapshot.screen_color[0] == 0.25
    assert snapshot.parent_part_index == 0


@pytest.mark.parametrize("color", list(ColorBlendType))
def test_all_exact_header_color_blend_types_are_preserved_for_renderer_admission(color):
    model, library, _ = fake_model()
    model.update()
    library.blend_modes[0] = int(color) | (int(AlphaBlendType.ATOP) << 8)
    snapshot = model.drawables()[0]
    assert snapshot.color_blend_type == int(color)
    assert snapshot.alpha_blend_type == int(AlphaBlendType.ATOP)


@pytest.mark.parametrize("alpha", list(AlphaBlendType))
def test_all_exact_header_alpha_blend_types_preserve_the_low_color_byte(alpha):
    model, library, _ = fake_model()
    model.update()
    library.blend_modes[0] = int(ColorBlendType.SCREEN) | (int(alpha) << 8)
    snapshot = model.drawables()[0]
    assert snapshot.color_blend_type == int(ColorBlendType.SCREEN)
    assert snapshot.alpha_blend_type == int(alpha)


@pytest.mark.parametrize("mode", [-1, 18, 5 << 8, 1 << 16, 0x7FFF_FFFF])
def test_undocumented_blend_encoding_never_escapes_as_a_supported_snapshot(mode):
    model, library, _ = fake_model()
    model.update()
    library.blend_modes[0] = mode
    with pytest.raises(NativeCoreError) as error:
        model.drawables()
    assert error.value.code == "unsupported_blend_mode"


@pytest.mark.parametrize("attribute", ["multiply_colors", "screen_colors"])
@pytest.mark.parametrize("component", ["X", "Y", "Z", "W"])
@pytest.mark.parametrize("value", [math.nan, math.inf, -math.inf])
@pytest.mark.parametrize("index", [0, 1])
def test_every_native_color_component_must_be_finite(attribute, component, value, index):
    model, library, _ = fake_model()
    model.update()
    model.drawables()
    cache = model._geometry_copy_cache
    setattr(getattr(library, attribute)[index], component, value)
    with pytest.raises(NativeCoreError, match="finite"):
        model.drawables()
    assert model._geometry_copy_cache is cache
    model.close()


def test_batched_state_refresh_preserves_exact_types_float32_bits_and_detached_snapshots():
    model, library, _ = fake_model()
    model.update()
    library.flags[0] = 255
    library.dynamic[0] = 129
    library.textures[0] = 2**31 - 1
    library.blend_modes[0] = int(ColorBlendType.COLOR) | (int(AlphaBlendType.DISJOINT_OVER) << 8)
    library.multiply_colors[0] = _CsmVector4(-.0, .1, 2., 3.)
    library.screen_colors[0] = _CsmVector4(-.25, -.0, .125, -2.)
    library.drawable_parents[0] = -1
    library.opacities[0] = -.0
    first = model.drawables()[0]
    for field in ("index", "texture_index", "constant_flags", "dynamic_flags", "render_order",
                  "blend_mode", "parent_part_index"):
        assert type(getattr(first, field)) is int
    assert type(first.opacity) is float and first.opacity == 0.
    assert math.copysign(1., first.opacity) == 1.
    assert math.copysign(1., library.opacities[0]) == -1.
    for color in (first.multiply_color, first.screen_color):
        assert type(color) is tuple and len(color) == 4
        assert all(type(component) is float for component in color)
    assert first.multiply_color == (-.0, float(ctypes.c_float(.1).value), 2., 3.)
    assert math.copysign(1., first.multiply_color[0]) == -1.
    assert math.copysign(1., first.screen_color[1]) == -1.
    library.flags[0] = 4
    library.dynamic[0] = 0
    library.textures[0] = 0
    library.blend_modes[0] = 0
    library.multiply_colors[0] = _CsmVector4(1., 1., 1., 1.)
    library.screen_colors[0] = _CsmVector4(0., 0., 0., 1.)
    library.drawable_parents[0] = 0
    library.opacities[0] = 1. + 6 * 2**-23
    refreshed = model.drawables()[0]
    assert refreshed.vertices is first.vertices and refreshed.uvs is first.uvs
    assert (refreshed.constant_flags, refreshed.dynamic_flags, refreshed.texture_index,
            refreshed.blend_mode, refreshed.parent_part_index, refreshed.opacity) == (4, 0, 0, 0, 0, 1.)
    assert refreshed.multiply_color == (1., 1., 1., 1.)
    assert refreshed.screen_color == (0., 0., 0., 1.)
    assert library.opacities[0] == 1. + 6 * 2**-23
    model.close()
    assert (first.constant_flags, first.dynamic_flags, first.texture_index,
            first.blend_mode, first.parent_part_index, first.opacity) == (255, 129, 2**31 - 1,
                int(ColorBlendType.COLOR) | (int(AlphaBlendType.DISJOINT_OVER) << 8), -1, 0.)
    assert is_native_drawable_copy(first) and is_native_drawable_copy(refreshed)


@pytest.mark.parametrize("attribute,invalid,error,code", [
    ("textures", -1, "texture", "core_contract"),
    ("blend_modes", -1, "high bits", "unsupported_blend_mode"),
    ("blend_modes", 0x10000, "high bits", "unsupported_blend_mode"),
    ("blend_modes", 0x12, "color or alpha", "unsupported_blend_mode"),
    ("blend_modes", 0x500, "color or alpha", "unsupported_blend_mode"),
    ("drawable_parents", -2, "existing part", "core_contract"),
    ("drawable_parents", 1, "existing part", "core_contract"),
    ("opacities", math.nan, "finite", "core_contract"),
    ("opacities", 1. + 9 * 2**-23, "opacity", "core_contract"),
])
@pytest.mark.parametrize("reader", ["drawables", "buffered_drawables"])
def test_late_hidden_drawable_state_rejection_keeps_last_cache_and_can_recover(
        attribute, invalid, error, code, reader):
    model, library, _ = fake_model()
    model.update()
    previous = getattr(model, reader)()
    assert not previous[1].visible
    cache = model._geometry_copy_cache
    values = getattr(library, attribute)
    original = values[1]
    values[1] = invalid
    with pytest.raises(NativeCoreError, match=error) as failure:
        getattr(model, reader)()
    assert failure.value.code == code and model._geometry_copy_cache is cache
    values[1] = original
    restored = getattr(model, reader)()
    assert restored == previous and restored[0].vertices == previous[0].vertices
    if reader == "drawables":
        assert restored[0].vertices is previous[0].vertices
    model.close()


def test_scalar_copy_generation_change_cannot_publish_proof_or_advance_cache(monkeypatch):
    model, _, _ = fake_model()
    model.update()
    model.drawables()
    cache = model._geometry_copy_cache
    original = native_core._copy_drawable_state
    def update_after_state_copy(*args):
        copied = original(*args)
        model.update()
        return copied
    with monkeypatch.context() as patch:
        patch.setattr(native_core, "_copy_drawable_state", update_after_state_copy)
        with pytest.raises(NativeCoreError, match="generation changed"):
            model.drawables()
    assert model._geometry_copy_cache is cache and model.generation == 2
    assert is_native_drawable_copy(model.drawables()[0])
    model.close()


def test_color_getter_contract_does_not_invent_unit_ranges_or_unused_alpha_semantics():
    model, library, _ = fake_model()
    model.update()
    library.multiply_colors[0] = _CsmVector4(2.0, -0.5, 1.25, 3.0)
    library.screen_colors[0] = _CsmVector4(-1.0, 4.0, 0.0, -2.0)
    snapshot = model.drawables()[0]
    assert snapshot.multiply_color == (2.0, -0.5, 1.25, 3.0)
    assert snapshot.screen_color == (-1.0, 4.0, 0.0, -2.0)


@pytest.mark.parametrize("attribute,item_type", [
    ("blend_modes", ctypes.c_int), ("drawable_parents", ctypes.c_int),
    ("multiply_colors", _CsmVector4), ("screen_colors", _CsmVector4),
])
def test_new_render_getter_arrays_require_their_complete_owned_span(attribute, item_type):
    model, library, _ = fake_model()
    model.update()
    end = model._model_buffer.address + model._model_buffer.size
    setattr(library, attribute, ctypes.c_void_p(end - ctypes.sizeof(item_type)))
    with pytest.raises(NativeCoreError, match="owned"):
        model.drawables()


@pytest.mark.parametrize("parent", [-2, 1, 100])
def test_drawable_parent_must_be_root_or_an_existing_part(parent):
    model, library, _ = fake_model()
    model.update()
    library.drawable_parents[0] = parent
    with pytest.raises(NativeCoreError, match="existing part"):
        model.drawables()


def test_part_hierarchy_allows_forward_indices_and_multiple_roots():
    def configure(library):
        library.part_parents[:] = [2, -1, -1, 1]
    model, _, _ = fake_model(part_count=4, before_catalogue=configure)
    assert [part.parent_part_index for part in model.parts] == [2, -1, -1, 1]


@pytest.mark.parametrize("parents", [[0, -1], [1, 0], [-2, -1], [2, -1]])
def test_invalid_parent_indices_self_parents_and_cycles_reject_model_catalogue(parents):
    def configure(library):
        library.part_parents[:] = parents
    with pytest.raises(NativeCoreError, match="part|cycle"):
        fake_model(part_count=2, before_catalogue=configure)


def test_part_hierarchy_deeper_than_python_recursion_limit_uses_bounded_iterative_walk():
    count = 2_000
    def configure(library):
        library.part_parents[:] = list(range(1, count)) + [-1]
    model, _, _ = fake_model(part_count=count, model_size=256 * 1024,
                             before_catalogue=configure)
    assert len(model.parts) == count
    assert model.parts[0].parent_part_index == 1
    assert model.parts[-1].parent_part_index == -1
