from copy import deepcopy
from dataclasses import FrozenInstanceError, replace
import math
import random
import struct
from types import SimpleNamespace

import pytest

from amika.avatar.native_physics import (
    MAX_WORK, NativePhysics, PhysicsController, PhysicsInput, PhysicsOutput,
    PhysicsParticle, PhysicsRange, PhysicsValidationError,
    UnsupportedPhysicsError, parse_physics,
)


PARAMETERS = {
    "angle": SimpleNamespace(minimum=-30.0, maximum=30.0, default=10.0),
    "result": SimpleNamespace(minimum=-100.0, maximum=100.0, default=0.0),
    "other": SimpleNamespace(minimum=0.0, maximum=1.0, default=.5),
}


def document(*, fps=30, kind="Angle", reflect=True, scale=10, weight=100):
    return {
        "Version": 3,
        "Meta": {"PhysicsSettingCount": 1, "TotalInputCount": 1,
                 "TotalOutputCount": 1, "VertexCount": 2, "Fps": fps,
                 "EffectiveForces": {"Gravity": {"X": 0, "Y": -1}, "Wind": {"X": 0, "Y": 0}}},
        "PhysicsSettings": [{"Id": "rig", "Input": [{"Source": {"Target": "Parameter", "Id": "angle"},
            "Weight": 100, "Type": kind, "Reflect": reflect}],
            "Output": [{"Destination": {"Target": "Parameter", "Id": "result"}, "Type": "Angle",
                "VertexIndex": 1, "Scale": scale, "Weight": weight, "Reflect": False}],
            "Vertices": [{"Position": {"X": 123, "Y": 456}, "Mobility": 0, "Delay": 1,
                           "Acceleration": 0, "Radius": 0},
                          {"Position": {"X": 99, "Y": 100}, "Mobility": 0, "Delay": 1,
                           "Acceleration": 0, "Radius": 1}],
            "Normalization": {"Position": {"Minimum": -1, "Maximum": 1, "Default": 0},
                              "Angle": {"Minimum": -30, "Maximum": 30, "Default": 0}}}],
    }


def controller(data=None, parameters=PARAMETERS):
    return PhysicsController(parse_physics(document() if data is None else data, parameters))


def first_particle_angle(degrees):
    # The reference rotates each strand direction by gravity difference / 5.
    radians = math.radians(degrees) / 5
    x = math.sin(radians)
    y = math.cos(radians) - math.sin(radians) ** 2
    return math.atan2(y, x) - math.pi / 2


def test_midpoint_normalization_ignores_core_default_and_first_output_is_one_step_late():
    value = controller()
    first = value.evaluate({"angle": 10}, 1 / 30)
    assert first["result"] == 0
    second = value.evaluate({"angle": 10}, 1 / 30)
    assert second["result"] == pytest.approx(first_particle_angle(10) * 10, abs=1e-6)
    assert value.step_count == 2
    assert value.changed_output_ids == ("result",)


def test_fixed_step_output_interpolates_previous_and_current_result():
    value = controller()
    value.evaluate({"angle": 30}, 1 / 30)
    half = value.evaluate({"angle": 30}, 1 / 60)
    assert value.step_count == 1
    assert value.remaining_time == pytest.approx(1 / 60)
    assert half["result"] == pytest.approx(first_particle_angle(30) * 5, abs=1e-6)


def test_outputs_do_not_activate_until_the_first_fixed_step():
    value = controller()
    result = value.evaluate({"angle": 30, "result": 40}, 1 / 60)
    assert result["result"] == 40
    assert value.changed_output_ids == ()
    result = value.evaluate({"angle": 30, "result": 40}, 1 / 60)
    assert result["result"] == 0


def test_reference_particle_initialization_uses_vertical_radii_not_authored_positions():
    first = controller()
    second_data = document()
    for particle in second_data["PhysicsSettings"][0]["Vertices"]:
        particle["Position"] = {"X": -10000, "Y": 5000}
    second = controller(second_data)
    for _ in range(3):
        assert first.evaluate({"angle": 25}, 1 / 30) == second.evaluate({"angle": 25}, 1 / 30)


def test_input_reflection_changes_normalized_sign():
    positive = controller(document(reflect=True))
    negative = controller(document(reflect=False))
    for _ in range(2):
        a = positive.evaluate({"angle": 30}, 1 / 30)
        b = negative.evaluate({"angle": 30}, 1 / 30)
    assert a["result"] == pytest.approx(-b["result"], abs=1e-6)


def test_output_reflection_changes_raw_angle_sign():
    data = document()
    data["PhysicsSettings"][0]["Output"][0]["Reflect"] = True
    a, b = controller(), controller(data)
    for _ in range(2):
        av = a.evaluate({"angle": 20}, 1 / 30)
        bv = b.evaluate({"angle": 20}, 1 / 30)
    assert av["result"] == pytest.approx(-bv["result"], abs=1e-6)


def test_weighted_output_blends_into_fresh_values_without_accumulating_between_frames():
    value = controller(document(weight=25))
    # Zero angle has zero pendulum output; repeated frames must remain 75% of
    # the fresh caller value, not progressively decay the previous return value.
    for _ in range(6):
        result = value.evaluate({"angle": 0, "result": 40}, 1 / 30)
        assert result["result"] == 30
        assert result["other"] == .5


def test_output_target_is_clamped_before_weighting():
    value = controller(document(scale=100000, weight=25))
    for _ in range(2):
        result = value.evaluate({"angle": 30, "result": 40}, 1 / 30)
    assert result["result"] == 5  # 40*.75 + clamped(-100)*.25


@pytest.mark.parametrize("kind", ["X", "Y"])
def test_xy_output_scale_preserves_inspected_reference_zero_translation_scale(kind):
    data = document()
    data["PhysicsSettings"][0]["Output"][0]["Type"] = kind
    value = controller(data)
    assert value.definition.settings[0].outputs[0].scale == 10
    assert value.definition.settings[0].outputs[0].effective_scale == 0
    for _ in range(4):
        assert value.evaluate({"angle": 30, "result": 12}, 1 / 30)["result"] == 0


@pytest.mark.parametrize("kind", ["X", "Y"])
def test_translation_inputs_move_root_and_produce_finite_angle_outputs(kind):
    value = controller(document(kind=kind))
    for _ in range(4):
        result = value.evaluate({"angle": 15}, 1 / 30)
        assert math.isfinite(result["result"])
    if kind == "X":
        assert result["result"] != 0


def test_gravity_and_wind_metadata_do_not_silently_replace_reference_runtime_options():
    data = document()
    data["Meta"]["EffectiveForces"] = {"Gravity": {"X": 1, "Y": 0}, "Wind": {"X": 30, "Y": 5}}
    normal, unusual = controller(), controller(data)
    assert unusual.definition.gravity == (1, 0)
    assert unusual.definition.wind == (30, 5)
    for _ in range(3):
        assert unusual.evaluate({"angle": 20}, 1 / 30) == normal.evaluate({"angle": 20}, 1 / 30)


def test_explicit_runtime_wind_changes_particle_output():
    definition = parse_physics(document(), PARAMETERS)
    normal, windy = PhysicsController(definition), PhysicsController(definition, wind=(1.0, 0.0))
    for _ in range(2):
        a, b = normal.evaluate({"angle": 0}, 1 / 30), windy.evaluate({"angle": 0}, 1 / 30)
    assert a["result"] == 0
    assert b["result"] != 0


def test_fps_zero_uses_frame_delta_and_retains_previous_output_lag():
    value = controller(document(fps=0))
    assert value.evaluate({"angle": 30}, .02)["result"] == 0
    result = value.evaluate({"angle": 30}, .04)
    assert result["result"] == pytest.approx(first_particle_angle(30) * 10, abs=1e-6)
    assert value.step_count == 2


def test_equivalent_elapsed_fixed_step_partitions_have_same_settled_result():
    a, b = controller(), controller()
    av = a.evaluate({"angle": 30}, .1)
    for _ in range(6):
        bv = b.evaluate({"angle": 30}, 1 / 60)
    assert a.step_count == b.step_count == 3
    assert av == bv


def test_input_cache_interpolates_new_frame_input_across_multiple_steps():
    a, b = controller(), controller()
    a.evaluate({"angle": 0}, 1 / 30)
    b.evaluate({"angle": 0}, 1 / 30)
    av = a.evaluate({"angle": 30}, 2 / 30)
    b.evaluate({"angle": 15}, 1 / 30)
    bv = b.evaluate({"angle": 30}, 1 / 30)
    assert av == bv


def test_reset_restores_particle_cache_and_output_history():
    value = controller()
    value.evaluate({"angle": 30}, .1)
    assert value.step_count == 3
    value.reset()
    assert value.step_count == 0 and value.remaining_time == 0
    assert value.changed_output_ids == ()
    assert value.evaluate({"angle": 30}, 1 / 30) == controller().evaluate({"angle": 30}, 1 / 30)


def test_zero_delta_returns_fresh_values_without_advancing_physics_or_interpolation():
    value = controller()
    value.evaluate({"angle": 30}, .1)
    steps = value.step_count
    result = value.evaluate({"angle": 5, "result": 22}, 0)
    assert result["result"] == 22 and result["angle"] == 5
    assert value.step_count == steps
    assert value.changed_output_ids == ()


def test_snapshots_and_admitted_data_are_immutable_independent_copies():
    data = document()
    definition = parse_physics(data, PARAMETERS)
    data["PhysicsSettings"][0]["Output"][0]["Scale"] = 0
    assert definition.settings[0].outputs[0].scale == 10
    with pytest.raises(TypeError):
        definition.parameters["angle"] = PhysicsRange(-1, 1, 0)
    with pytest.raises(FrozenInstanceError):
        definition.settings[0].outputs[0].weight = 0
    value = PhysicsController(definition)
    previous = value.evaluate({"angle": 30}, 1 / 30)
    value.evaluate({"angle": 30}, 1 / 30)
    assert previous["result"] == 0
    with pytest.raises(TypeError):
        previous["result"] = 1


@pytest.mark.parametrize("delta", [True, -1, 2, float("nan"), float("inf"), 10 ** 1000, 1e-10, "0.01"])
def test_invalid_deltas_leave_history_unchanged(delta):
    value = controller()
    before = deepcopy(value._runtime)
    with pytest.raises(PhysicsValidationError):
        value.evaluate({"angle": 30}, delta)
    assert value._runtime == before


@pytest.mark.parametrize("values", [{"unknown": 1}, {"angle": True}, {"angle": float("nan")}, [], {"angle": 10 ** 1000}])
def test_invalid_frame_values_leave_history_unchanged(values):
    value = controller()
    before = deepcopy(value._runtime)
    with pytest.raises(PhysicsValidationError):
        value.evaluate(values, 1 / 30)
    assert value._runtime == before


def test_degenerate_particle_failure_is_atomic():
    data = document(kind="Y")
    value = controller(data)
    before = deepcopy(value._runtime)
    # Root moves exactly onto the child and there is no acceleration.
    with pytest.raises(PhysicsValidationError, match="degenerate"):
        value.evaluate({"angle": 30}, 1 / 30)
    assert value._runtime == before


def test_work_budget_rejection_does_not_advance_or_allocate_frame_state(monkeypatch):
    import amika.avatar.native_physics as physics
    assert MAX_WORK > 0
    value = controller()
    before = deepcopy(value._runtime)
    monkeypatch.setattr(physics, "MAX_WORK", 1)
    with pytest.raises(PhysicsValidationError, match="work budget"):
        value.evaluate({"angle": 30}, .1)
    assert value._runtime == before


@pytest.mark.parametrize("key,bad", [("Version", True), ("Version", 4), ("Meta", []), ("PhysicsSettings", {}),
                                      ("PhysicsSettings", [None])])
def test_document_shapes_and_version_are_admitted_before_any_runtime(key, bad):
    data = document()
    data[key] = bad
    with pytest.raises(PhysicsValidationError):
        parse_physics(data, PARAMETERS)


@pytest.mark.parametrize("key,bad", [("PhysicsSettingCount", 2), ("TotalInputCount", 0),
    ("TotalOutputCount", 10), ("VertexCount", 1), ("Fps", -1), ("Fps", .5), ("Fps", 5e-324),
    ("Fps", 121), ("Fps", float("nan")),
    ("PhysicsSettingCount", True)])
def test_counts_and_fps_must_match_actual_bounded_rig(key, bad):
    data = document()
    data["Meta"][key] = bad
    with pytest.raises(PhysicsValidationError):
        parse_physics(data, PARAMETERS)


def test_aggregate_count_overflow_rejects_before_constructing_invalid_excess_components():
    data = document()
    # The excess second group contains nonobjects. Its declared-count overflow
    # must reject before processing any attacker-supplied component in it.
    second = deepcopy(data["PhysicsSettings"][0])
    second["Id"] = "excess"
    second["Input"] = [None]
    data["PhysicsSettings"].append(second)
    data["Meta"]["PhysicsSettingCount"] = 2
    with pytest.raises(PhysicsValidationError, match="aggregate count"):
        parse_physics(data, PARAMETERS)


def test_work_budget_includes_full_parameter_cache_interpolation():
    parameters = dict(PARAMETERS)
    parameters.update({f"extra_{i}": SimpleNamespace(minimum=-1, maximum=1, default=0)
                       for i in range(8192 - len(PARAMETERS))})
    value = controller(document(fps=120), parameters)
    with pytest.raises(PhysicsValidationError, match="work budget"):
        value.evaluate({"angle": 30}, 1)
    assert value.step_count == 0 and value.remaining_time == 0


@pytest.mark.parametrize("field,member,bad", [("Input", "Type", "Position"), ("Input", "Reflect", 1),
    ("Input", "Weight", -1), ("Input", "Weight", 101), ("Output", "VertexIndex", 0),
    ("Output", "VertexIndex", 2), ("Output", "VertexIndex", True), ("Output", "Scale", float("inf")),
    ("Output", "Weight", 101), ("Output", "Type", "Opacity")])
def test_invalid_target_components_are_rejected(field, member, bad):
    data = document()
    data["PhysicsSettings"][0][field][0][member] = bad
    with pytest.raises(PhysicsValidationError):
        parse_physics(data, PARAMETERS)


@pytest.mark.parametrize("field", ["Input", "Output"])
@pytest.mark.parametrize("bad", [{"Target": "PartOpacity", "Id": "angle"},
                                 {"Target": "Parameter", "Id": "absent"},
                                 {"Target": "Parameter", "Id": "bad\0id"}])
def test_unknown_or_unsupported_core_targets_are_not_silently_skipped(field, bad):
    data = document()
    data["PhysicsSettings"][0][field][0]["Source" if field == "Input" else "Destination"] = bad
    with pytest.raises(PhysicsValidationError):
        parse_physics(data, PARAMETERS)


@pytest.mark.parametrize("key,bad", [("Mobility", -1), ("Mobility", 2), ("Delay", -1),
    ("Acceleration", -1), ("Radius", 0), ("Radius", -1), ("Position", {"X": float("nan"), "Y": 0})])
def test_invalid_child_particle_dynamics_are_rejected(key, bad):
    data = document()
    data["PhysicsSettings"][0]["Vertices"][1][key] = bad
    with pytest.raises(PhysicsValidationError):
        parse_physics(data, PARAMETERS)


def test_normalization_default_must_lie_in_range_and_reversed_bounds_are_sorted():
    data = document()
    norm = data["PhysicsSettings"][0]["Normalization"]["Angle"]
    norm.update(Minimum=30, Maximum=-30)
    assert parse_physics(data, PARAMETERS).settings[0].angle.minimum == -30
    norm["Default"] = 40
    with pytest.raises(PhysicsValidationError):
        parse_physics(data, PARAMETERS)


@pytest.mark.parametrize("bad", [{"angle": SimpleNamespace(minimum=5, maximum=-5, default=0)},
    {"angle": SimpleNamespace(minimum=-5, maximum=5, default=6)}, {"angle": object()}, {"bad\0id": PARAMETERS["angle"]}])
def test_actual_core_catalogue_is_required_and_copied(bad):
    with pytest.raises(PhysicsValidationError):
        parse_physics(document(), bad)


def test_public_definition_replacement_cannot_bypass_catalogue_and_aggregate_admission():
    definition = parse_physics(document(), PARAMETERS)
    with pytest.raises(UnsupportedPhysicsError):
        replace(definition, parameters={})
    with pytest.raises(PhysicsValidationError):
        replace(definition, settings=list(definition.settings))
    with pytest.raises(PhysicsValidationError):
        replace(definition, settings=definition.settings * 2)
    with pytest.raises(PhysicsValidationError):
        replace(definition, gravity=[0, -1])


def test_public_components_require_immutable_bounds_particles_and_valid_values():
    with pytest.raises(PhysicsValidationError):
        PhysicsParticle([0, 1], 1, 1, 1, 1)
    with pytest.raises(PhysicsValidationError):
        PhysicsInput("angle", "X", 100, 1)
    with pytest.raises(PhysicsValidationError):
        PhysicsOutput("result", "Angle", 1, 10, -1, False)
    setting = parse_physics(document(), PARAMETERS).settings[0]
    with pytest.raises(PhysicsValidationError):
        replace(setting, inputs=list(setting.inputs))
    with pytest.raises(PhysicsValidationError):
        replace(setting, particles=setting.particles[:1])


def test_empty_valid_rig_is_a_bounded_passthrough():
    definition = NativePhysics(PARAMETERS, (), 0, (0, -1), (0, 0))
    value = PhysicsController(definition)
    assert value.evaluate({"angle": 22}, .1) == {"angle": 22, "result": 0, "other": .5}
    assert value.step_count == 0


def test_group_outputs_feed_later_group_inputs_within_the_same_step():
    data = document()
    second = deepcopy(data["PhysicsSettings"][0])
    second["Id"] = "later"
    second["Input"][0]["Source"]["Id"] = "result"
    second["Output"][0]["Destination"]["Id"] = "other"
    second["Output"][0]["Reflect"] = False
    data["PhysicsSettings"].append(second)
    for field in ("PhysicsSettingCount", "TotalInputCount", "TotalOutputCount", "VertexCount"):
        data["Meta"][field] *= 2
    value = controller(data)
    first = value.evaluate({"angle": 30}, 1 / 30)
    second = value.evaluate({"angle": 30}, 1 / 30)
    assert first["other"] == 0
    assert second["other"] > 0


def stabilization_document(**options):
    data = document(**options)
    data["PhysicsSettings"][0]["Vertices"][1].update(Acceleration=1, Mobility=.8)
    return data


def test_stabilization_settles_force_direction_without_advancing_time():
    value = controller(stabilization_document())
    result = value.stabilize({"angle": 30})
    assert result["result"] == pytest.approx(-math.pi / 6 * 10, abs=1e-6)
    assert value.step_count == 0 and value.remaining_time == 0
    assert value.changed_output_ids == ("result",)
    assert value._runtime.current == value._runtime.previous
    assert value._runtime.strands[0][1].velocity == (0, 0)
    assert value._runtime.strands[0][1].gravity == pytest.approx((.5, math.sqrt(3) / 2))
    with pytest.raises(TypeError):
        result["result"] = 0


def test_stabilized_outputs_apply_before_first_fixed_step_and_remain_stable_after_it():
    value = controller(stabilization_document())
    expected = value.stabilize({"angle": 30})
    assert value.evaluate({"angle": 30}, 1 / 60) == expected
    assert value.step_count == 0
    assert value.evaluate({"angle": 30}, 1 / 60) == expected
    assert value.step_count == 1


def test_stabilization_preserves_elapsed_remainder_and_step_counter():
    value = controller(stabilization_document())
    value.evaluate({"angle": 12}, .05)
    old_steps, old_remainder = value.step_count, value.remaining_time
    value.stabilize({"angle": -20})
    assert value.step_count == old_steps == 1
    assert value.remaining_time == old_remainder == pytest.approx(1 / 60)


def test_stabilization_primes_input_cache_with_original_values_before_output_weighting():
    value = controller(stabilization_document(weight=35))
    result = value.stabilize({"angle": 30, "result": 40})
    assert result["result"] == pytest.approx(40 * .65 - math.pi / 6 * 10 * .35, abs=1e-6)
    assert value._runtime.inputs["result"] == 40
    # Weights already admitted/preprocessed by the owner are used once.
    assert value.evaluate({"angle": 30, "result": 40}, 1 / 60) == result
    assert value.stabilize({"angle": 30, "result": 40}) == result


def test_stabilization_output_target_clamps_before_weighting():
    value = controller(stabilization_document(weight=25, scale=100000))
    assert value.stabilize({"angle": 30, "result": 40})["result"] == 5


def test_stabilization_propagates_output_to_later_rig_without_polluting_input_history():
    data = stabilization_document()
    second = deepcopy(data["PhysicsSettings"][0])
    second["Id"] = "later"
    second["Input"][0]["Source"]["Id"] = "result"
    second["Output"][0]["Destination"]["Id"] = "other"
    data["PhysicsSettings"].append(second)
    for field in ("PhysicsSettingCount", "TotalInputCount", "TotalOutputCount", "VertexCount"):
        data["Meta"][field] *= 2
    value = controller(data)
    result = value.stabilize({"angle": 30, "result": 0})
    first = -math.pi / 6 * 10
    second_angle = first / 100 * 30
    assert result["result"] == pytest.approx(first, abs=1e-6)
    assert result["other"] == pytest.approx(-math.radians(second_angle) * 10, abs=1e-6)
    assert value._runtime.inputs["result"] == 0
    assert value._runtime.inputs["other"] == .5


def test_stabilization_keeps_sequential_input_rotation_and_absolute_movement_threshold():
    data = stabilization_document()
    data["PhysicsSettings"][0]["Input"].append({"Source": {"Target": "Parameter", "Id": "angle"},
        "Weight": 100, "Type": "X", "Reflect": True})
    data["Meta"]["TotalInputCount"] = 2
    value = controller(data)
    value.stabilize({"angle": 30})
    root = value._runtime.strands[0][0]
    assert root.position == pytest.approx((math.sqrt(3) / 2, -math.sqrt(3) / 4))
    # The fixture has no position input. Positive wind makes X=.0001, under
    # the .001 absolute-position threshold; gravity itself stays unchanged.
    tiny_wind = PhysicsController(parse_physics(stabilization_document(), PARAMETERS), wind=(.0001, 0))
    tiny_wind.stabilize({"angle": 0})
    assert tiny_wind._runtime.strands[0][1].position[0] == 0
    assert tiny_wind._runtime.strands[0][1].gravity == (0, 1)


def test_stabilization_uses_explicit_runtime_wind_and_preserves_xy_zero_scale():
    data = stabilization_document()
    windy = PhysicsController(parse_physics(data, PARAMETERS), wind=(1, 0))
    assert windy.stabilize({"angle": 0})["result"] == pytest.approx(-math.pi / 4 * 10, abs=1e-6)
    for kind in ("X", "Y"):
        data["PhysicsSettings"][0]["Output"][0]["Type"] = kind
        assert controller(data).stabilize({"angle": 30, "result": 40})["result"] == 0


def test_stabilization_zero_force_failure_keeps_previous_history_and_change_evidence():
    value = controller(document())
    value.evaluate({"angle": 30}, .1)
    before, changed = deepcopy(value._runtime), value.changed_output_ids
    # A valid admitted strand with zero acceleration still evaluates, but has
    # no direction to normalize when stabilization is explicitly requested.
    with pytest.raises(PhysicsValidationError, match="degenerate"):
        value.stabilize({"angle": 5})
    assert value._runtime == before and value.changed_output_ids == changed


@pytest.mark.parametrize("values", [{"unknown": 1}, {"angle": True}, {"angle": float("nan")}, [],
                                   {"angle": 10 ** 1000}])
def test_invalid_stabilization_values_leave_history_unchanged(values):
    value = controller(stabilization_document())
    value.stabilize({"angle": 20})
    before, changed = deepcopy(value._runtime), value.changed_output_ids
    with pytest.raises(PhysicsValidationError):
        value.stabilize(values)
    assert value._runtime == before and value.changed_output_ids == changed


def test_later_stabilization_failure_does_not_commit_earlier_rig_outputs():
    data = stabilization_document()
    later = deepcopy(data["PhysicsSettings"][0])
    later["Id"] = "degenerate"
    later["Vertices"][1]["Acceleration"] = 0
    data["PhysicsSettings"].append(later)
    for field in ("PhysicsSettingCount", "TotalInputCount", "TotalOutputCount", "VertexCount"):
        data["Meta"][field] *= 2
    value = controller(data)
    before = deepcopy(value._runtime)
    base = {"angle": 30, "result": 40}
    with pytest.raises(PhysicsValidationError, match="degenerate"):
        value.stabilize(base)
    assert value._runtime == before and value.changed_output_ids == ()
    assert base == {"angle": 30, "result": 40}


def test_stabilization_work_rejection_precedes_runtime_copy(monkeypatch):
    import amika.avatar.native_physics as physics
    value = controller(stabilization_document())
    before = deepcopy(value._runtime)
    monkeypatch.setattr(physics, "MAX_WORK", 1)
    monkeypatch.setattr(physics, "_copy_runtime", lambda _: pytest.fail("work rejection must precede allocation"))
    with pytest.raises(PhysicsValidationError, match="work budget"):
        value.stabilize({"angle": 30})
    assert value._runtime == before


def test_reset_discards_stabilized_output_readiness():
    value = controller(stabilization_document())
    value.stabilize({"angle": 30})
    value.reset()
    assert value._runtime.outputs_ready is False
    assert value.evaluate({"angle": 30, "result": 22}, 1 / 60)["result"] == 22


def test_stabilization_empty_rig_is_immutable_default_filling_passthrough():
    definition = NativePhysics(PARAMETERS, (), 0, (0, -1), (0, 0))
    value = PhysicsController(definition)
    assert value.stabilize({"angle": 22}) == {"angle": 22, "result": 0, "other": .5}
    assert value.step_count == 0 and value.remaining_time == 0 and value.changed_output_ids == ()


@pytest.mark.parametrize("operation", ["evaluate", "stabilize"])
def test_successful_physics_commit_leaves_held_previous_runtime_unchanged(operation):
    value = controller(stabilization_document())
    value.evaluate({"angle": 12, "result": 21}, .05)
    held = value._runtime
    before = deepcopy(held)
    if operation == "evaluate":
        value.evaluate({"angle": -25, "result": 38}, .15)
    else:
        value.stabilize({"angle": -25, "result": 38})
    assert value._runtime is not held and held == before
    assert value._runtime.strands is not held.strands
    assert value._runtime.current is not held.current
    assert value._runtime.previous is not held.previous
    assert value._runtime.inputs is not held.inputs
    for fresh_strand, old_strand in zip(value._runtime.strands, held.strands):
        assert fresh_strand is not old_strand
        assert all(fresh is not old for fresh, old in zip(fresh_strand, old_strand))
    for rows in (value._runtime.current, value._runtime.previous):
        assert all(type(row) is tuple for row in rows)
        with pytest.raises(TypeError):
            rows[0][0] = 9


@pytest.mark.parametrize("failure_call", [2, 4])
def test_later_setting_or_substep_failure_preserves_all_committed_history(monkeypatch, failure_call):
    data = stabilization_document()
    later = deepcopy(data["PhysicsSettings"][0])
    later["Id"] = "later"
    later["Input"][0]["Source"]["Id"] = "result"
    later["Output"][0]["Destination"]["Id"] = "other"
    data["PhysicsSettings"].append(later)
    for field in ("PhysicsSettingCount", "TotalInputCount", "TotalOutputCount", "VertexCount"):
        data["Meta"][field] *= 2
    value = controller(data)
    value.evaluate({"angle": 12}, .05)
    held, changed = value._runtime, value.changed_output_ids
    before = deepcopy(held)
    base = {"angle": -25, "result": 38}
    advance = value._advance_setting
    calls = 0

    def failing_advance(*args):
        nonlocal calls
        result = advance(*args)
        calls += 1
        if calls == failure_call:
            raise PhysicsValidationError("Injected later setting failure.")
        return result

    monkeypatch.setattr(value, "_advance_setting", failing_advance)
    with pytest.raises(PhysicsValidationError, match="later setting"):
        value.evaluate(base, .15)
    assert calls == failure_call
    assert value._runtime is held and held == before
    assert value.changed_output_ids == changed
    assert base == {"angle": -25, "result": 38}


def test_frame_work_rejection_precedes_runtime_clone(monkeypatch):
    import amika.avatar.native_physics as physics
    value = controller(stabilization_document())
    held = value._runtime
    monkeypatch.setattr(physics, "MAX_WORK", 1)
    monkeypatch.setattr(physics, "_copy_runtime", lambda _: pytest.fail("work rejection must precede allocation"))
    with pytest.raises(PhysicsValidationError, match="work budget"):
        value.evaluate({"angle": 30}, .1)
    assert value._runtime is held


def test_float32_conversion_preserves_storage_bits_and_overflow_rejection():
    from amika.avatar.native_physics import _f32
    randomizer = random.Random(810234)
    values = [0., -0., 2 ** -149, -2 ** -149, 2 ** -150, -2 ** -150,
              2 ** -151, -2 ** -151, float("inf"), -float("inf"), float("nan")]
    for _ in range(4096):
        values.append(struct.unpack("<d", randomizer.getrandbits(64).to_bytes(8, "little"))[0])
        bits = randomizer.randrange(0x7f7fffff)
        lower = struct.unpack("<f", bits.to_bytes(4, "little"))[0]
        upper = struct.unpack("<f", (bits + 1).to_bytes(4, "little"))[0]
        midpoint = lower + (upper - lower) * .5
        for value in (lower, upper, midpoint, math.nextafter(midpoint, -math.inf),
                      math.nextafter(midpoint, math.inf)):
            values.extend((value, -value))
    for value in values:
        if not math.isfinite(value):
            with pytest.raises(PhysicsValidationError, match="nonfinite"):
                _f32(value)
            continue
        try:
            expected = struct.pack("<f", value)
        except (OverflowError, struct.error):
            with pytest.raises(PhysicsValidationError, match="float32 storage"):
                _f32(value)
        else:
            assert struct.pack("<f", _f32(value)) == expected


@pytest.mark.parametrize("lower,upper", [(-1., 1.), (0., 1.), (-0., 1.),
    (-1., 0.), (-1., -0.), (-0., 0.), (0., -0.)])
@pytest.mark.parametrize("weight", [0, 35, 100])
def test_output_clamp_preserves_bound_ties_and_signed_zero_bits(lower, upper, weight):
    parameters = dict(PARAMETERS)
    parameters["result"] = PhysicsRange(lower, upper, 0.)
    value = controller(parameters=parameters)
    output = PhysicsOutput("result", "Angle", 1, 1, weight, False)
    targets = [0., -0., lower, upper, math.nextafter(lower, -math.inf),
               math.nextafter(lower, math.inf), math.nextafter(upper, -math.inf),
               math.nextafter(upper, math.inf), float("inf"), -float("inf"), float("nan")]
    for target in targets:
        for initial in (0., -0., lower, upper):
            fraction = weight / 100.
            expected = initial * (1 - fraction) + max(lower, min(upper, target)) * fraction
            values = {"result": initial}
            value._apply_output(values, output, target)
            assert struct.pack("<f", values["result"]) == struct.pack("<f", expected)

