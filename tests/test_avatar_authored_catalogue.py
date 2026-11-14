"""Prepared offset bounds retain full frame admission without mutable sharing."""

from collections.abc import Mapping
from copy import copy, deepcopy
import gc
from types import SimpleNamespace
import weakref

import pytest

from amika.avatar import authored_catalogue as catalogue_module
from amika.avatar.authored_catalogue import authored_catalogue, prepare_authored_catalogue
from amika.avatar.authored_parameters import (
    AuthoredParameterError, apply_motion_offsets, resolve_motion_parameters,
)
from amika.avatar.body_motion import (
    BodyMotionController, apply_idle_physics_body_offsets, resolve_physics_body_parameters,
)
from amika.avatar.native_motion import MotionValidationError, ParameterRange


def parameters():
    return {
        "ParamAngleX": ParameterRange(-30, 30, 3),
        "ParamBodyAngleX": ParameterRange(-30, 40, 5),
        "other": ParameterRange(-1, 1, 0),
    }


def defaults(catalogue):
    return {name: bounds.default for name, bounds in catalogue.items()}


def test_prepared_bounds_are_detached_immutable_primitives():
    source = parameters()
    token = prepare_authored_catalogue(source)
    admitted = authored_catalogue(token)
    assert all(type(name) is str for name in admitted)
    assert all(type(value) is float for bounds in admitted.values() for value in bounds)
    object.__setattr__(source["ParamAngleX"], "maximum", 400.)
    source.clear()
    assert admitted["ParamAngleX"].maximum == 30.
    assert set(admitted) == {"ParamAngleX", "ParamBodyAngleX", "other"}
    with pytest.raises(TypeError):
        admitted["extra"] = ParameterRange(-1, 1, 0)
    with pytest.raises(AttributeError):
        admitted["ParamAngleX"].maximum = 20.
    assert authored_catalogue(token) is admitted


@pytest.mark.parametrize("duplicate", [copy, deepcopy])
def test_copied_token_does_not_copy_admission(duplicate):
    token = prepare_authored_catalogue(parameters())
    with pytest.raises(MotionValidationError, match="not admitted"):
        authored_catalogue(duplicate(token))


def test_forged_and_subclass_tokens_do_not_confer_admission():
    with pytest.raises(MotionValidationError, match="not admitted"):
        authored_catalogue(catalogue_module._PreparedCatalogue())
    class Subclass(catalogue_module._PreparedCatalogue):
        pass
    forged = Subclass()
    forged.bounds = parameters()
    with pytest.raises(MotionValidationError):
        authored_catalogue(forged)


def test_token_lifetime_releases_sidecar_even_when_bounds_are_retained():
    gc.collect()
    before = len(catalogue_module._prepared_catalogues)
    token = prepare_authored_catalogue(parameters())
    bounds = authored_catalogue(token)
    token_reference = weakref.ref(token)
    assert len(catalogue_module._prepared_catalogues) == before + 1
    del token
    gc.collect()
    assert token_reference() is None
    assert len(catalogue_module._prepared_catalogues) == before
    assert bounds["ParamAngleX"].default == 3.


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), True, "3", 10**1000])
def test_prepared_frames_still_reject_nonfinite_or_non_numeric_values(bad):
    source = parameters()
    token = prepare_authored_catalogue(source)
    values = defaults(source)
    values["other"] = bad
    with pytest.raises(AuthoredParameterError):
        apply_motion_offsets(values, token, {})
    with pytest.raises(AuthoredParameterError):
        apply_idle_physics_body_offsets(values, token)


@pytest.mark.parametrize("change", ["missing", "extra"])
def test_prepared_frames_require_exact_complete_names(change):
    source = parameters()
    token = prepare_authored_catalogue(source)
    values = defaults(source)
    if change == "missing":
        values.pop("other")
    else:
        values["extra"] = 0
    with pytest.raises(AuthoredParameterError):
        apply_motion_offsets(values, token, {})
    with pytest.raises(AuthoredParameterError):
        apply_idle_physics_body_offsets(values, token)


def test_foreign_bounds_getters_are_read_once_before_implicit_resolution():
    reads = {"minimum": 0, "maximum": 0, "default": 0}
    class Bounds:
        def __getattribute__(self, name):
            if name in reads:
                reads[name] += 1
                assert reads[name] == 1, "Implicit resolution must reuse admitted bounds."
                return {"minimum": -30, "maximum": 30, "default": 0}[name]
            return super().__getattribute__(name)
    result = apply_motion_offsets({"ParamAngleX": 0}, {"ParamAngleX": Bounds()}, {"headX": 1})
    assert result == {"ParamAngleX": 1}
    assert reads == {"minimum": 1, "maximum": 1, "default": 1}


def test_foreign_mutations_are_revalidated_on_next_call():
    source = parameters()
    values = defaults(source)
    assert apply_motion_offsets(values, source, {"headX": 1})["ParamAngleX"] == 4.
    object.__setattr__(source["ParamAngleX"], "maximum", float("nan"))
    with pytest.raises(MotionValidationError):
        apply_motion_offsets(values, source, {})
    with pytest.raises(MotionValidationError):
        apply_idle_physics_body_offsets(values, source)


@pytest.mark.parametrize("kind", ["oversized", "duplicates"])
def test_deceptive_mapping_cannot_publish_partial_or_unbounded_admission(kind):
    gc.collect()
    before = len(catalogue_module._prepared_catalogues)
    emitted = []
    class Dishonest(Mapping):
        def __len__(self):
            return 1
        def __iter__(self):
            return iter(("p",))
        def __getitem__(self, key):
            return ParameterRange(-1, 1, 0)
        def items(self):
            count = catalogue_module.MAX_PARAMETERS + 3 if kind == "oversized" else 2
            for index in range(count):
                emitted.append(index)
                yield (f"p{index}" if kind == "oversized" else "p"), ParameterRange(-1, 1, 0)
    with pytest.raises(MotionValidationError):
        prepare_authored_catalogue(Dishonest())
    assert len(emitted) == (catalogue_module.MAX_PARAMETERS + 1 if kind == "oversized" else 2)
    assert len(catalogue_module._prepared_catalogues) == before


def test_preparation_rejects_string_subclasses_and_failed_ranges_before_publication():
    class Key(str):
        pass
    before = len(catalogue_module._prepared_catalogues)
    with pytest.raises(MotionValidationError):
        prepare_authored_catalogue({Key("p"): ParameterRange(-1, 1, 0)})
    with pytest.raises(MotionValidationError):
        prepare_authored_catalogue({"good": ParameterRange(-1, 1, 0),
            "bad": SimpleNamespace(minimum=0, maximum=1, default=2)})
    assert len(catalogue_module._prepared_catalogues) == before


@pytest.mark.parametrize("reverse", [False, True])
def test_prepared_offset_and_body_outputs_and_history_match_public_path(reverse):
    source = parameters()
    source["ParamAngleY"] = ParameterRange(-30, 30, -3)
    source["ParamBodyAngleY"] = ParameterRange(-30, 30, 0)
    if reverse:
        source = dict(reversed(tuple(source.items())))
    token = prepare_authored_catalogue(source)
    physics = ("ParamBodyAngleX", "ParamBodyAngleY")
    assert resolve_motion_parameters(token, physics) == resolve_motion_parameters(source, physics)
    body_parameters = resolve_physics_body_parameters(source, physics)
    assert resolve_physics_body_parameters(token, physics) == body_parameters
    plain_body, prepared_body = BodyMotionController(source, physics), BodyMotionController(token, physics)
    for index in range(60):
        values = defaults(source)
        values["ParamAngleX"] = (index % 11 - 5) * 12.
        values["ParamBodyAngleX"] = (index % 7 - 3) * 25.
        pose = {"headX": index % 5 - 2, "bodyX": index % 9 - 4, "bodyY": .2}
        idle = {"headY": -.3, "bodyX": .7, "bodyY": -.4}
        left = apply_motion_offsets(values, source, pose, idle, physics_outputs=physics)
        right = apply_motion_offsets(values, token, pose, idle, physics_outputs=physics)
        assert left == right
        left, right = plain_body.update(left, pose, .016), prepared_body.update(right, pose, .016)
        assert left == right and plain_body.offsets == prepared_body.offsets
        assert apply_idle_physics_body_offsets(left, source, body_parameters, idle) == (
            apply_idle_physics_body_offsets(right, token, body_parameters, idle))
