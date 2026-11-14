from copy import deepcopy
from dataclasses import FrozenInstanceError, replace
import math
import struct
from types import SimpleNamespace

import pytest

from amika.avatar.native_expression import (
    MAX_ACTIVE_EXPRESSIONS, MAX_EXPRESSION_PARAMETERS, MAX_FADE_SECONDS,
    ExpressionController, ExpressionParameter, ExpressionValidationError,
    parse_expression,
)
from amika.avatar.native_motion import ParameterRange


CATALOGUE = {"Angle": ParameterRange(-30, 30, 0), "Eye": ParameterRange(0, 1, 1)}


def document(value=8, *, identity="Angle", blend="Add", fade_in=0, fade_out=0):
    return {"Type": "Live2D Expression", "FadeInTime": fade_in, "FadeOutTime": fade_out,
            "Parameters": [{"Id": identity, "Value": value, "Blend": blend}]}


def expression(value=8, **kwargs):
    return parse_expression(document(value, **kwargs), CATALOGUE)


def virtual_expression(value=8, **kwargs):
    return parse_expression(document(value, identity="Absent", **kwargs), CATALOGUE,
        missing_parameters="virtual", virtual_parameters=("Absent",))


@pytest.mark.parametrize("blend,value,base,expected", [("Add", 8, 2, 10),
    ("Multiply", 3, 2, 6), ("Overwrite", -8, 2, -8)])
def test_virtual_expression_uses_explicit_namespace_and_unclamped_float32_value(blend, value, base, expected):
    asset = virtual_expression(value, blend=blend)
    assert asset.parameters == CATALOGUE and "Absent" not in asset.parameters
    assert asset.virtual_parameters == ("Absent",) and asset.skipped_parameters == ()
    controller = ExpressionController(CATALOGUE, virtual_parameters=("Absent",))
    controller.start(asset, 0)
    result = controller.compose({"Angle": 100, "Absent": base}, 0)
    assert result["Angle"] == 30 and result["Absent"] == expected
    with pytest.raises(TypeError):
        result["Absent"] = 0


def test_virtual_expression_zero_default_and_float32_rounding_do_not_create_core_ranges():
    controller = ExpressionController(CATALOGUE, virtual_parameters=("Absent",))
    assert controller.compose({}, 0)["Absent"] == 0
    controller.start(virtual_expression(.1, blend="Add"), 0)
    value = controller.compose({}, 0)["Absent"]
    assert value == struct.unpack("<f", struct.pack("<f", .1))[0]
    assert "Absent" not in controller.parameters


def test_virtual_expression_requires_both_mode_and_declared_id_before_start():
    with pytest.raises(ExpressionValidationError):
        parse_expression(document(identity="Absent"), CATALOGUE, missing_parameters="virtual")
    with pytest.raises(ExpressionValidationError):
        parse_expression(document(identity="Absent"), CATALOGUE, virtual_parameters=("Absent",))
    with pytest.raises(ExpressionValidationError):
        ExpressionController(CATALOGUE).start(virtual_expression(), 0)
    with pytest.raises(ExpressionValidationError):
        ExpressionController(CATALOGUE, virtual_parameters=("different",)).start(virtual_expression(), 0)
    with pytest.raises(ExpressionValidationError):
        ExpressionController(CATALOGUE | {"Absent": ParameterRange(-1, 1, 0)}).start(virtual_expression(), 0)


def test_ignored_expression_is_not_silently_promoted_by_a_registered_virtual_model():
    ignored = parse_expression(document(identity="Absent"), CATALOGUE, missing_parameters="ignore")
    controller = ExpressionController(CATALOGUE, virtual_parameters=("Absent",))
    with pytest.raises(ExpressionValidationError):
        controller.start(ignored, 0)
    assert controller.current_token is None and controller.compose({}, 0)["Absent"] == 0


@pytest.mark.parametrize("ids", [("Angle",), ("Absent", "Absent"), ("",), ("nul\0",), ("x" * 257,), (1,)])
def test_virtual_expression_namespace_rejects_collisions_invalid_and_duplicate_ids(ids):
    with pytest.raises(ExpressionValidationError):
        ExpressionController(CATALOGUE, virtual_parameters=ids)


@pytest.mark.parametrize("base", [True, float("nan"), float("inf"), 1e9 + 1])
def test_invalid_virtual_expression_base_preserves_owned_entry_and_time(base):
    controller = ExpressionController(CATALOGUE, virtual_parameters=("Absent",))
    token = controller.start(virtual_expression(), 0)
    entries = list(controller._entries)
    with pytest.raises(ExpressionValidationError):
        controller.compose({"Absent": base}, .5)
    assert controller.current_token == token and controller._entries == entries
    assert controller._last_time == 0
    assert controller.compose({"Absent": 0}, .5)["Absent"] == 8


def test_virtual_expression_overflow_does_not_commit_pruning_or_time():
    controller = ExpressionController(CATALOGUE, virtual_parameters=("Absent",))
    controller.start(virtual_expression(1e9, fade_out=.5), 0)
    controller.start(virtual_expression(1e9), .1)
    entries = list(controller._entries)
    token = controller.current_token
    with pytest.raises(ExpressionValidationError):
        controller.compose({"Absent": 1e9}, .8)
    assert controller._entries == entries and controller.current_token == token
    assert controller._last_time == .1
    assert controller.compose({"Absent": 0}, .8)["Absent"] == 1e9
    assert len(controller._entries) == 1


def test_virtual_expression_controllers_do_not_share_values_or_cancellation():
    first = ExpressionController(CATALOGUE, virtual_parameters=("Absent",))
    second = ExpressionController(CATALOGUE, virtual_parameters=("Absent",))
    asset = virtual_expression(5)
    token = first.start(asset, 0)
    second.start(asset, 0)
    assert second.cancel(token, .5) is False
    assert first.compose({"Absent": 3}, .5)["Absent"] == 8
    assert second.compose({"Absent": 0}, .5)["Absent"] == 5


@pytest.mark.parametrize("blend,value,expected", [("Add", 8, 10), ("Multiply", 3, 6),
                                                  ("Overwrite", -8, -8)])
def test_single_expression_preserves_frame_base_and_blend_operation(blend, value, expected):
    controller = ExpressionController(CATALOGUE)
    controller.start(expression(value, blend=blend), 0)
    assert controller.compose({"Angle": 2}, 0)["Angle"] == expected
    assert controller.compose({"Angle": 2}, 1)["Angle"] == expected
    # Expression results never become the controller's base for later frames.
    assert controller.compose({"Angle": 3}, 2)["Angle"] == {
        "Add": 11, "Multiply": 9, "Overwrite": -8}[blend]


@pytest.mark.parametrize("blend,value,expected", [("Add", 8, 6), ("Multiply", 3, 4),
                                                  ("Overwrite", -8, -3)])
def test_sine_fade_blends_each_operation_against_current_base(blend, value, expected):
    controller = ExpressionController(CATALOGUE)
    controller.start(expression(value, blend=blend, fade_in=2), 0)
    assert controller.compose({"Angle": 2}, 0)["Angle"] == 2
    assert controller.compose({"Angle": 2}, 1)["Angle"] == pytest.approx(expected)


@pytest.mark.parametrize("blend", [None, "Unrecognized", ""])
def test_missing_null_and_unknown_blend_labels_recover_as_add(blend):
    data = document(blend=blend)
    if blend is None:
        del data["Parameters"][0]["Blend"]
    parsed = parse_expression(data, CATALOGUE)
    assert parsed.values[0].blend == "Add"


def test_default_fades_and_expression_persist_until_explicit_stop():
    data = document()
    del data["FadeInTime"]
    del data["FadeOutTime"]
    controller = ExpressionController(CATALOGUE)
    parsed = parse_expression(data, CATALOGUE)
    assert (parsed.fade_in, parsed.fade_out) == (1, 1)
    token = controller.start(parsed, 0)
    assert controller.compose({}, 0.5)["Angle"] == pytest.approx(4)
    assert controller.compose({}, 400)["Angle"] == 8
    assert controller.current_token == token
    assert controller.stop(400)
    assert controller.compose({}, 400)["Angle"] == 0
    assert controller.current_token is None


def test_component_crossfade_does_not_add_two_expression_offsets():
    controller = ExpressionController(CATALOGUE)
    controller.start(expression(8, fade_out=2), 0)
    controller.compose({"Angle": 2}, 1)
    controller.start(expression(4, fade_in=2), 1)
    # Components transition from Add 8 to Add 4; they do not sum to Add 12.
    assert controller.compose({"Angle": 2}, 2)["Angle"] == pytest.approx(8)
    assert controller.compose({"Angle": 2}, 3)["Angle"] == 6


def test_replacement_crossfades_between_different_blend_components():
    controller = ExpressionController(CATALOGUE)
    controller.start(expression(8, fade_out=2), 0)
    controller.start(expression(3, blend="Multiply", fade_in=2), 1)
    # Half crossfade gives Add 4 and Multiply 2, applied to the same base 2.
    assert controller.compose({"Angle": 2}, 2)["Angle"] == pytest.approx(12)


def test_replacement_refreshes_overwrite_from_the_current_motion_base():
    controller = ExpressionController(CATALOGUE)
    controller.start(expression(8, blend="Overwrite", fade_out=2), 0)
    controller.start(expression(4, blend="Overwrite", fade_in=2), 1)
    # The reference manager resets overwrite components to the motion base
    # before each incoming expression; it does not blend old Overwrite 8.
    assert controller.compose({"Angle": 2}, 2)["Angle"] == pytest.approx(3)


def test_incoming_disjoint_expression_removes_outgoing_overwrite_component():
    controller = ExpressionController(CATALOGUE)
    controller.start(expression(8, blend="Overwrite", fade_out=2), 0)
    controller.start(expression(0, identity="Eye", blend="Overwrite", fade_in=2), 1)
    assert controller.compose({"Angle": 2, "Eye": 1}, 2) == pytest.approx({"Angle": 2, "Eye": .5})


def test_incoming_expression_neutralizes_parameters_it_does_not_animate():
    controller = ExpressionController(CATALOGUE)
    controller.start(expression(8, fade_out=2), 0)
    controller.start(expression(0, identity="Eye", blend="Overwrite", fade_in=2), 1)
    frame = controller.compose({"Angle": 2, "Eye": 1}, 2)
    assert frame == pytest.approx({"Angle": 6, "Eye": 0.5})
    assert controller.compose({"Angle": 2, "Eye": 1}, 3) == {"Angle": 2, "Eye": 0}


def test_cancel_fades_to_new_base_then_retires_owned_expression():
    controller = ExpressionController(CATALOGUE)
    token = controller.start(expression(8), 0)
    assert controller.cancel(token, 2, fade_out=2)
    assert controller.current_token is None
    assert controller.compose({"Angle": 2}, 2)["Angle"] == 10
    assert controller.compose({"Angle": 4}, 3)["Angle"] == pytest.approx(8)
    assert controller.compose({"Angle": 4}, 4)["Angle"] == 4
    assert not controller.cancel(token, 4)


def test_repeat_cancel_can_only_shorten_existing_fade_without_gain():
    controller = ExpressionController(CATALOGUE)
    token = controller.start(expression(8), 0)
    controller.cancel(token, 1, fade_out=4)
    before = controller.compose({}, 2)["Angle"]
    assert not controller.cancel(token, 2, fade_out=10)
    assert controller.compose({}, 2)["Angle"] == before
    assert controller.cancel(token, 2, fade_out=1)
    assert controller.compose({}, 2)["Angle"] == before
    assert controller.compose({}, 3)["Angle"] == 0


def test_cancel_during_fade_in_cannot_continue_increasing_expression_strength():
    controller = ExpressionController(CATALOGUE)
    token = controller.start(expression(8, fade_in=10), 0)
    strength = controller.compose({}, 1)["Angle"]
    controller.cancel(token, 1, fade_out=10)
    assert controller.compose({}, 1)["Angle"] == strength
    assert 0 < controller.compose({}, 2)["Angle"] < strength
    assert controller.compose({}, 11)["Angle"] == 0


def test_late_cancel_cannot_clear_replacement_or_foreign_controller():
    controller = ExpressionController(CATALOGUE)
    old = controller.start(expression(8, fade_out=2), 0)
    current = controller.start(expression(4), 1)
    foreign = ExpressionController(CATALOGUE).start(expression(9), 0)
    assert controller.cancel(old, 1, fade_out=0)
    assert not controller.cancel(foreign, 1)
    assert controller.current_token == current
    assert controller.compose({}, 1)["Angle"] == 4


def test_neutral_stop_cancels_outgoing_as_well_as_current_expression():
    controller = ExpressionController(CATALOGUE)
    controller.start(expression(8, fade_out=2), 0)
    controller.start(expression(4, fade_in=2), 1)
    assert controller.stop(1)
    assert controller.compose({"Angle": 5}, 1)["Angle"] == 5
    assert not controller.stop(1)


def test_clear_evidence_includes_outgoing_fades_and_never_advances_the_clock():
    controller = ExpressionController(CATALOGUE)
    assert controller.is_clear
    token = controller.start(expression(8, fade_out=2), 0)
    assert not controller.is_clear
    assert controller.cancel(token, 1)
    assert controller.current_token is None and not controller.is_clear
    before = controller._last_time, tuple(controller._entries)
    assert not controller.is_clear
    assert (controller._last_time, tuple(controller._entries)) == before
    assert controller.stop(1)
    assert controller.is_clear and controller.compose({"Angle": 5}, 1)["Angle"] == 5


def test_zero_weight_and_empty_expression_never_invent_parameter_values():
    controller = ExpressionController(CATALOGUE)
    controller.start(expression(20), 0, weight=0)
    assert controller.compose({"Angle": 3}, 0)["Angle"] == 3
    controller.stop(0)
    empty = parse_expression({"Parameters": []}, CATALOGUE)
    controller.start(empty, 0)
    assert controller.compose({"Angle": 3}, 1) == {"Angle": 3, "Eye": 1}


def test_zero_weight_outgoing_entry_cannot_influence_an_incoming_expression():
    controller = ExpressionController(CATALOGUE)
    controller.start(expression(8, fade_out=2), 0, weight=0)
    controller.start(expression(4, fade_in=2), 0)
    assert controller.compose({}, 1)["Angle"] == pytest.approx(2)


def test_core_clamps_expression_target_before_outer_weighted_set():
    controller = ExpressionController(CATALOGUE)
    controller.start(expression(100, blend="Overwrite", fade_in=2), 0)
    assert controller.compose({}, 0.5)["Angle"] == pytest.approx(30 * (0.5 - math.sqrt(2) / 4))
    assert controller.compose({}, 1)["Angle"] == pytest.approx(15)
    controller.stop(1)
    controller.start(expression(1e9, blend="Multiply"), 1)
    assert controller.compose({"Angle": -30}, 1)["Angle"] == -30


def test_explicit_missing_parameter_fallback_validates_and_records_skipped_ids():
    data = document(identity="Absent")
    with pytest.raises(ExpressionValidationError):
        parse_expression(data, CATALOGUE)
    ignored = parse_expression(data, CATALOGUE, missing_parameters="ignore")
    assert ignored.skipped_parameters == ("Absent",)
    assert ignored.values == ()
    controller = ExpressionController(CATALOGUE)
    controller.start(ignored, 0)
    assert controller.compose({}, 2) == {"Angle": 0, "Eye": 1}
    data["Parameters"][0]["Value"] = math.nan
    with pytest.raises(ExpressionValidationError):
        parse_expression(data, CATALOGUE, missing_parameters="ignore")


def test_ignored_id_cannot_be_reused_when_a_different_model_exposes_it():
    ignored = parse_expression(document(identity="Absent"), CATALOGUE, missing_parameters="ignore")
    other = ExpressionController({**CATALOGUE, "Absent": ParameterRange(-1, 1, 0)})
    with pytest.raises(ExpressionValidationError):
        other.start(ignored, 0)


def test_admission_copies_parameter_ranges_documents_and_readonly_frames():
    ranges = {"Angle": SimpleNamespace(minimum=-30, maximum=30, default=0)}
    data = document()
    parsed = parse_expression(data, ranges)
    data["Parameters"][0]["Value"] = 20
    ranges["Angle"].maximum = 10
    assert parsed.parameters["Angle"].maximum == 30
    assert parsed.values[0].value == 8
    with pytest.raises(TypeError):
        parsed.parameters["Angle"] = ParameterRange(-1, 1, 0)
    with pytest.raises(FrozenInstanceError):
        parsed.values[0].value = 5
    controller = ExpressionController(CATALOGUE)
    controller.start(parsed, 0)
    frame = controller.compose({}, 0)
    with pytest.raises(TypeError):
        frame["Angle"] = 0
    controller.stop(1)
    controller.compose({}, 1)
    assert frame["Angle"] == 8


def test_ranges_from_a_different_core_are_rejected_before_replacement():
    controller = ExpressionController(CATALOGUE)
    token = controller.start(expression(), 0)
    other = parse_expression(document(), {"Angle": ParameterRange(-1, 1, 0)})
    with pytest.raises(ExpressionValidationError):
        controller.start(other, 1)
    assert controller.current_token == token
    assert controller.compose({}, 1)["Angle"] == 8


def test_queue_limit_preserves_owner_and_expired_entries_are_reusable():
    controller = ExpressionController(CATALOGUE)
    for _ in range(MAX_ACTIVE_EXPRESSIONS):
        token = controller.start(expression(8, fade_in=4, fade_out=4), 0)
    with pytest.raises(ExpressionValidationError):
        controller.start(expression(4), 0)
    assert controller.current_token == token
    # Expired outgoing entries are removed before admission.
    replacement = controller.start(expression(4), 4)
    assert controller.current_token == replacement
    assert controller.compose({}, 4)["Angle"] == 4


@pytest.mark.parametrize("value", [True, None, "1", math.nan, math.inf, -math.inf, 10**400])
def test_invalid_parameter_values_are_rejected(value):
    with pytest.raises(ExpressionValidationError):
        parse_expression(document(value), CATALOGUE)


@pytest.mark.parametrize("value", [True, None, "1", -1, math.nan, math.inf, MAX_FADE_SECONDS + 1])
def test_invalid_fades_are_rejected(value):
    with pytest.raises(ExpressionValidationError):
        parse_expression(document(fade_in=value), CATALOGUE)


@pytest.mark.parametrize("identity", [None, "", "a\x00b", "x" * 257, "\ud800"])
def test_invalid_ids_are_rejected(identity):
    with pytest.raises(ExpressionValidationError):
        parse_expression(document(identity=identity), CATALOGUE)


@pytest.mark.parametrize("data", [None, [], {}, {"Parameters": None}, {"Parameters": {}},
                                  {"Parameters": [None]}, {"Type": "other", "Parameters": []}])
def test_malformed_expression_shapes_are_rejected(data):
    with pytest.raises(ExpressionValidationError):
        parse_expression(data, CATALOGUE)


def test_duplicate_and_oversized_entries_are_not_silently_dropped():
    data = document()
    data["Parameters"].append(deepcopy(data["Parameters"][0]))
    with pytest.raises(ExpressionValidationError):
        parse_expression(data, CATALOGUE)
    data["Parameters"] = [{}] * (MAX_EXPRESSION_PARAMETERS + 1)
    with pytest.raises(ExpressionValidationError):
        parse_expression(data, CATALOGUE)


@pytest.mark.parametrize("bounds", [None, (-1, 1, 0),
    SimpleNamespace(minimum=1, maximum=-1, default=0),
    SimpleNamespace(minimum=0, maximum=1, default=2),
    SimpleNamespace(minimum=False, maximum=1, default=0)])
def test_invalid_structural_core_bounds_are_rejected(bounds):
    with pytest.raises(ExpressionValidationError):
        parse_expression(document(), {"Angle": bounds})


@pytest.mark.parametrize("now", [-1, True, "0", math.nan, math.inf])
def test_invalid_clocks_do_not_change_expression_owner(now):
    controller = ExpressionController(CATALOGUE)
    token = controller.start(expression(), 1)
    with pytest.raises(ExpressionValidationError):
        controller.stop(now)
    assert controller.current_token == token
    assert controller.compose({}, 1)["Angle"] == 8


def test_backward_clock_and_invalid_base_do_not_mutate_owner_or_clock():
    controller = ExpressionController(CATALOGUE)
    token = controller.start(expression(), 2)
    for base, now in (({}, 1), ({"Absent": 1}, 4), ({"Angle": math.nan}, 4)):
        with pytest.raises(ExpressionValidationError):
            controller.compose(base, now)
    assert controller.current_token == token
    assert controller.compose({}, 2)["Angle"] == 8


@pytest.mark.parametrize("weight", [-1, 2, True, math.nan, "1"])
def test_invalid_start_weight_preserves_owner(weight):
    controller = ExpressionController(CATALOGUE)
    token = controller.start(expression(), 0)
    with pytest.raises(ExpressionValidationError):
        controller.start(expression(4), 1, weight=weight)
    assert controller.current_token == token


def test_public_dataclass_replacement_cannot_bypass_admission():
    parsed = expression()
    for changes in ({"fade_in": -1}, {"values": []}, {"skipped_parameters": ["Absent"]},
                    {"values": (ExpressionParameter("Absent", 1),)},
                    {"skipped_parameters": ("Angle",)},
                    {"values": parsed.values * 2}):
        with pytest.raises(ExpressionValidationError):
            replace(parsed, **changes)
