"""Missing-ID state admission and ownership without native SDK execution."""

from dataclasses import replace
import math
import struct
from types import MappingProxyType

import pytest

from amika.avatar import native_virtual as virtual


def state():
    result = virtual.VirtualState(("real-parameter",), ("real-part",))
    result.register_ids(("missing", "other"), ("missing",))
    return result


def test_explicit_namespaces_start_zero_and_stay_independent_across_models_and_kinds():
    first, second = state(), state()
    first.set_parameter("missing", 4.0)
    first.set_part_opacity("missing", -3.0)
    assert first.parameter_ids == ("missing", "other") and first.part_ids == ("missing",)
    assert first.parameter_values() == {"missing": 4.0, "other": 0.0}
    assert first.part_opacities() == {"missing": -3.0}
    assert second.parameter_values() == {"missing": 0.0, "other": 0.0}
    assert second.part_opacities() == {"missing": 0.0}
    first.register_ids(("other", "missing"), ("missing",))
    assert first.parameter_ids == ("missing", "other")


@pytest.mark.parametrize("parameters,parts", [
    (("valid", "valid"), ()), (("real-parameter",), ()), (("valid",), ("real-part",)),
    (("valid",), ("part", "part")), (("",), ()), (("x\0",), ()),
    (("x" * 257,), ()), (("\ud800",), ()), ((True,), ()), ("missing", ()),
])
def test_invalid_registration_batch_does_not_partially_allocate_either_namespace(parameters, parts):
    result = virtual.VirtualState(("real-parameter",), ("real-part",))
    with pytest.raises(virtual.VirtualValueError):
        result.register_ids(parameters, parts)
    assert result.parameter_ids == result.part_ids == ()


def test_parameter_and_part_allocation_limits_preserve_prior_state(monkeypatch):
    result = state()
    monkeypatch.setattr(virtual, "MAX_VIRTUAL_PARAMETERS", 2)
    with pytest.raises(virtual.VirtualValueError):
        result.register_ids(("new",), ("new-part",))
    assert result.parameter_ids == ("missing", "other") and result.part_ids == ("missing",)
    monkeypatch.setattr(virtual, "MAX_VIRTUAL_PARTS", 1)
    with pytest.raises(virtual.VirtualValueError):
        result.register_ids((), ("new-part",))
    assert result.part_ids == ("missing",)


def test_weighted_add_multiply_and_virtual_parts_have_no_invented_model_clamp():
    result = state()
    result.set_parameter("missing", 8.0)
    result.set_parameter("missing", -4.0, .25)
    assert result.parameter_values()["missing"] == 5.0
    result.add_parameter("missing", 10.0, .5)
    assert result.parameter_values()["missing"] == 10.0
    result.multiply_parameter("missing", -3.0, .5)
    assert result.parameter_values()["missing"] == -10.0
    result.set_parameter("missing", 6.0, 2.0)
    assert result.parameter_values()["missing"] == 22.0
    result.set_part_opacity("missing", 2.5)
    assert result.part_opacities()["missing"] == 2.5


def test_float32_storage_and_signed_zero_are_detached_from_input_maps():
    result = state()
    parameters = {"missing": .1, "other": -0.0}
    parts = {"missing": -.1}
    frame = result.prepare_frame(parameters, parts)
    parameters["missing"] = parts["missing"] = 9.0
    result.commit_frame(frame)
    assert result.parameter_values()["missing"] == struct.unpack("<f", struct.pack("<f", .1))[0]
    assert math.copysign(1.0, result.parameter_values()["other"]) == -1.0
    assert result.part_opacities()["missing"] == struct.unpack("<f", struct.pack("<f", -.1))[0]
    with pytest.raises(TypeError):
        frame.parameters["missing"] = 1.0


@pytest.mark.parametrize("invalid", [True, math.nan, math.inf, -math.inf, 1e10, 10**1000, object()])
def test_late_invalid_value_preserves_complete_virtual_state(invalid):
    result = state()
    before = result.snapshot()
    with pytest.raises(virtual.VirtualValueError):
        result.prepare_frame({"missing": 1.0, "other": invalid}, {"missing": 2.0})
    assert result.snapshot().parameters == before.parameters
    assert result.part_opacities() == before.part_opacities


def test_virtual_arithmetic_overflow_and_unregistered_ids_leave_previous_values():
    result = state()
    result.set_parameter("missing", 1e9)
    before = result.snapshot()
    for operation in (lambda: result.add_parameter("missing", 1e9),
                      lambda: result.multiply_parameter("missing", 1e9),
                      lambda: result.set_parameter("unselected", 1.0),
                      lambda: result.set_part_opacity("unselected", .5)):
        with pytest.raises(virtual.VirtualValueError):
            operation()
        assert result.snapshot().parameters == before.parameters
        assert result.part_opacities() == before.part_opacities


def test_snapshot_rollback_is_explicit_and_cannot_cross_models_or_registry_changes():
    first, second = state(), state()
    before = first.snapshot()
    first.set_parameter("missing", 4.0)
    with pytest.raises(virtual.VirtualValueError):
        first.commit_frame(before)
    first.restore(before)
    assert first.parameter_values()["missing"] == 0.0
    with pytest.raises(virtual.VirtualValueError):
        second.restore(before)
    first.register_ids(("new",))
    with pytest.raises(virtual.VirtualValueError):
        first.restore(before)


def test_constructed_or_mutated_frame_has_no_trust_and_cannot_publish_invalid_values():
    result = state()
    frame = result.snapshot()
    for changed in (replace(frame, parameters=MappingProxyType({"missing": math.nan, "other": 0.0})),
                    replace(frame, parameters=MappingProxyType({"missing": 1.0})),
                    virtual.VirtualFrame(frame.parameters, frame.part_opacities)):
        with pytest.raises(virtual.VirtualValueError):
            result.commit_frame(changed)
    assert result.parameter_values() == {"missing": 0.0, "other": 0.0}


def test_snapshot_maps_remain_readable_after_close_but_all_operations_are_fenced():
    result = state()
    result.set_parameter("missing", 3.0)
    snapshot = result.snapshot()
    values = result.parameter_values()
    result.close()
    assert values == snapshot.parameters == {"missing": 3.0, "other": 0.0}
    for operation in (result.snapshot, result.parameter_values, result.part_opacities,
                      lambda: result.register_ids(("new",)), lambda: result.restore(snapshot)):
        with pytest.raises(virtual.VirtualValueError, match="closed"):
            operation()
