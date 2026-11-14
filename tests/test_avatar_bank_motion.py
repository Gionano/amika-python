from copy import deepcopy
from dataclasses import FrozenInstanceError, replace
import math

import pytest

from amika.avatar import bank_motion
from amika.avatar.bank_motion import (
    BankCurve, BankPoint, BankSegment, BankValidationError, CompiledMotion,
    compile_motion, sample_motion, weighted_choice,
)


def document(data=None, *, duration=3, target="Parameter", identity="ParamAngleX"):
    return {"Meta": {"Duration": duration, "Loop": True, "AreBeziersRestricted": True},
            "Curves": [{"Target": target, "Id": identity,
                        "Segments": [0, -6, 0, 3, 6] if data is None else data}]}


def test_linear_targets_use_fresh_dicts_and_hold_after_last_point():
    motion = compile_motion(document([0, -6, 0, 2, 6]))
    assert [sample_motion(motion, time)["ParamAngleX"]
            for time in (-1, 0, 0.5, 1, 2, 3, 200)] == [-6, -6, -3, 0, 6, 6, 6]
    result = sample_motion(motion, 1)
    result["ParamAngleX"] = 50
    assert sample_motion(motion, 1)["ParamAngleX"] == 0


def test_clamps_motion_time_before_sampling_without_modulo_or_fades():
    data = document([0, 0, 0, 4, 8], duration=2)
    assert sample_motion(data, 200) == {"ParamAngleX": 4}
    assert sample_motion(data, -200) == {"ParamAngleX": 0}


def test_inverse_step_returns_start_at_exact_start_then_end():
    motion = compile_motion(document([0.25, 2, 3, 1, 8], duration=1))
    assert [sample_motion(motion, time)["ParamAngleX"]
            for time in (0, 0.25, 0.25001, 0.5, 1)] == [2, 2, 8, 8, 8]


def test_step_and_next_segment_at_boundary_match_authored_sampler():
    motion = compile_motion(document([0, 0, 2, 1, 4, 3, 2, 8, 0, 3, 12]))
    assert [sample_motion(motion, time)["ParamAngleX"]
            for time in (0, 0.999, 1, 1.0001, 2, 2.5, 3)] == [0, 0, 4, 8, 8, 10, 12]


def test_bezier_always_solves_control_time_with_24_bisections():
    # At u=.5, time=.275 and value=1. Restricted bank metadata is ignored.
    data = document([0, 0, 1, 0.1, 0, 0.3, 0, 1, 8], duration=1)
    assert sample_motion(data, 0.275)["ParamAngleX"] == pytest.approx(1, abs=3e-7)
    assert sample_motion(data, 0)["ParamAngleX"] == 0
    assert sample_motion(data, 1)["ParamAngleX"] == 8
    data["Meta"]["AreBeziersRestricted"] = False
    assert sample_motion(data, 0.275)["ParamAngleX"] == pytest.approx(1, abs=3e-7)


def test_initial_only_curve_is_a_valid_constant():
    assert sample_motion(document([0.5, 7]), 0) == {"ParamAngleX": 7}
    assert sample_motion(document([0.5, 7]), 3) == {"ParamAngleX": 7}


def test_negative_initial_time_and_crossed_bezier_handles_keep_bank_semantics():
    data = document([-1, 0, 1, 0.8, 0, 0.2, 0, 1, 8], duration=1)
    assert math.isfinite(sample_motion(data, 0.5)["ParamAngleX"])


def test_parameter_only_filter_ignores_other_targets_without_reading_their_segments():
    data = document()
    data["Curves"].extend([{"Target": "Model", "Id": "Opacity", "Segments": None},
                           {"Target": "PartOpacity", "Id": "Part01"}])
    assert sample_motion(data, 1.5) == {"ParamAngleX": 0}
    assert sample_motion({"Meta": {"Duration": 1}}, 0) == {}


def test_compile_copies_document_and_all_nested_points():
    data = document()
    original = deepcopy(data)
    motion = compile_motion(data)
    data["Curves"][0]["Segments"][-1] = 88
    data["Meta"]["Duration"] = 99
    assert sample_motion(motion, 3) == {"ParamAngleX": 6}
    assert motion.duration == original["Meta"]["Duration"]
    with pytest.raises(FrozenInstanceError):
        motion.duration = 7
    with pytest.raises(FrozenInstanceError):
        motion.curves[0].initial.value = 8


@pytest.mark.parametrize("duration", [None, True, "1", 0, -1, math.inf, math.nan, 3601, 10**400])
def test_invalid_duration_rejects(duration):
    with pytest.raises(BankValidationError):
        compile_motion(document(duration=duration))


@pytest.mark.parametrize("data", [[], [0], [0, math.nan], [0, True],
                                   [0, 0, True, 1, 1], [0, 0, 4, 1, 1],
                                   [0, 0, 0, 1], [0, 0, 1, 0.2, 0, 1, 1],
                                   [0, 0, 0, 0, 1], [0, 0, 0, -1, 1],
                                   [0, 0, 0, math.inf, 1], [0, 0, 0, 1, 1e10]])
def test_malformed_curve_rejects(data):
    with pytest.raises(BankValidationError):
        compile_motion(document(data))


@pytest.mark.parametrize("identity", [None, "", "x\x00", "x" * 257, "\ud800"])
def test_invalid_ids_reject(identity):
    with pytest.raises(BankValidationError):
        compile_motion(document(identity=identity))


def test_duplicate_parameter_ids_reject_instead_of_overwriting():
    data = document()
    data["Curves"].append(deepcopy(data["Curves"][0]))
    with pytest.raises(BankValidationError, match="unique"):
        compile_motion(data)


@pytest.mark.parametrize("time", [True, None, "1", math.nan, math.inf, 1e13, 10**400])
def test_sample_time_rejects_invalid_numbers(time):
    with pytest.raises(BankValidationError):
        sample_motion(document(), time)


def test_compiled_objects_cannot_bypass_validation():
    point = BankPoint(0, 0)
    segment = BankSegment(0, point, (BankPoint(1, 1),))
    curve = BankCurve("p", point, (segment,))
    assert CompiledMotion(1, (curve,)).duration == 1
    with pytest.raises(BankValidationError):
        BankPoint(0, math.nan)
    with pytest.raises(BankValidationError):
        BankSegment(True, point, (BankPoint(1, 1),))
    with pytest.raises(BankValidationError):
        BankCurve("p", point, [segment])
    with pytest.raises(BankValidationError):
        BankCurve("p", BankPoint(0, 1), (segment,))
    with pytest.raises(BankValidationError):
        replace(CompiledMotion(1, (curve,)), curves=(curve, curve))


def test_aggregate_limits_reject_before_expanding_points(monkeypatch):
    monkeypatch.setattr(bank_motion, "_MAX_ENCODED_VALUES", 4)
    with pytest.raises(BankValidationError, match="encoded"):
        compile_motion(document())
    monkeypatch.setattr(bank_motion, "_MAX_ENCODED_VALUES", 20)
    monkeypatch.setattr(bank_motion, "MAX_BANK_SEGMENTS", 1)
    with pytest.raises(BankValidationError, match="excessive"):
        compile_motion(document([0, 0, 0, 1, 1, 0, 2, 0]))


def test_weighted_choice_skips_bad_weights_without_random_when_empty():
    def unexpected():
        pytest.fail("No eligible choice should consume randomness")
    items = [{"id": str(index), "weight": weight}
             for index, weight in enumerate((0, -1, math.nan, math.inf, True, "1", None))]
    assert weighted_choice(items, random_source=unexpected) is None
    assert weighted_choice([], random_source=unexpected) is None


def test_weighted_choice_excludes_prior_when_multiple_positive_candidates():
    items = [{"id": "a", "weight": 9}, {"id": "b", "weight": 1},
             {"id": "c", "weight": 0}]
    assert weighted_choice(items, "a", lambda: 0) is items[1]
    assert weighted_choice(items[:1], "a", lambda: 0) is items[0]
    assert weighted_choice([items[0], items[0]], "a", lambda: 0) is None


def test_ticket_boundary_selects_next_positive_candidate_and_clamps_random():
    items = [{"id": "a", "weight": 1}, {"id": "b", "weight": 3}]
    assert weighted_choice(items, random_source=lambda: 0.249999) is items[0]
    assert weighted_choice(items, random_source=lambda: 0.25) is items[1]
    assert weighted_choice(items, random_source=lambda: -1) is items[0]
    assert weighted_choice(items, random_source=lambda: 1) is items[1]
    assert weighted_choice(items, random_source=lambda: math.inf) is items[1]
    assert weighted_choice(items, random_source=lambda: math.nan) is items[0]


def test_random_number_conversion_keeps_overflow_sign_and_common_coercions():
    items = [{"id": "a", "weight": 1}, {"id": "b", "weight": 1}]
    assert weighted_choice(items, random_source=lambda: -(10**400)) is items[0]
    assert weighted_choice(items, random_source=lambda: 10**400) is items[1]
    assert weighted_choice(items, random_source=lambda: True) is items[1]
    assert weighted_choice(items, random_source=lambda: "1") is items[1]
    assert weighted_choice(items, random_source=lambda: None) is items[0]


def test_absent_item_id_is_distinct_from_explicit_previous_none():
    items = [{"weight": 1}, {"weight": 1}]
    assert weighted_choice(items, random_source=lambda: 0.9) is items[1]


def test_weighted_selection_does_not_mutate_input():
    items = [{"id": "a", "weight": 1}, {"id": "b", "weight": 1}]
    original = deepcopy(items)
    assert weighted_choice(items, random_source=lambda: 0.9) is items[1]
    assert items == original


def test_weighted_choice_budgets_and_shapes_reject(monkeypatch):
    with pytest.raises(BankValidationError):
        weighted_choice([1])
    with pytest.raises(BankValidationError):
        weighted_choice([{"id": "a", "weight": 1e10}])
    monkeypatch.setattr(bank_motion, "MAX_BANK_ITEMS", 1)
    with pytest.raises(BankValidationError):
        weighted_choice([{}, {}])
