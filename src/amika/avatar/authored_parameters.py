"""Pure parameter and model-local adapters for the authored pose controllers.

Only the supplied Core catalogue participates in discovery. Missing controls
remain explicit, and offsets are composed on a fresh frame after expressions.
Malformed external numeric data is rejected rather than silently substituted.
"""

from collections.abc import Mapping
import math
import struct
from types import MappingProxyType

from .authored_catalogue import authored_catalogue as _catalogue
from .native_motion import _identifier, MAX_PARAMETERS


class AuthoredParameterError(ValueError):
    """An authored frame cannot be applied to the supplied Core catalogue."""


PARAMETER_IDS = MappingProxyType({
    "headX": ("ParamAngleX",), "headY": ("ParamAngleY",), "headZ": ("ParamAngleZ",),
    "eyeX": ("ParamEyeBallX",), "eyeY": ("ParamEyeBallY",),
    "browL": ("ParamBrowLAngle", "ParamBrowLY"),
    "browR": ("ParamBrowRAngle", "ParamBrowRY"),
    "bodyX": ("ParamBodyAngleX", "ParamBodyX"),
    "bodyY": ("ParamBodyAngleY", "ParamBodyY"), "bodyZ": ("ParamBodyAngleZ",),
})


def _number(value):
    if type(value) not in (int, float):
        raise AuthoredParameterError("Authored frame values must be finite numbers.")
    try:
        value = float(value)
    except OverflowError:
        raise AuthoredParameterError("Authored frame values exceed their numeric limit.") from None
    if not math.isfinite(value) or abs(value) > 1e9:
        raise AuthoredParameterError("Authored frame values exceed their numeric limit.")
    return value


def _ids(values, *, limit=MAX_PARAMETERS):
    if not isinstance(values, (list, tuple, set, frozenset, Mapping)) or len(values) > limit:
        raise AuthoredParameterError("A bounded parameter ID collection is required.")
    return tuple(_identifier(value) for value in values)


def _pose(values, keys=PARAMETER_IDS):
    if not isinstance(values, Mapping):
        raise AuthoredParameterError("An authored pose mapping is required.")
    return {key: _number(values[key]) if key in values else 0.0 for key in keys}


def _values(values, catalogue):
    if not isinstance(values, Mapping) or set(values) != set(catalogue):
        raise AuthoredParameterError("A complete Core parameter frame is required.")
    return {name: _number(value) for name, value in values.items()}


def resolve_motion_parameters(catalogue, physics_outputs=()):
    """Select the first real candidate not driven by physics, including fallbacks."""
    catalogue = _catalogue(catalogue)
    return _resolve_admitted_motion_parameters(catalogue, physics_outputs)


def _resolve_admitted_motion_parameters(catalogue, physics_outputs):
    outputs = set(_ids(physics_outputs))
    return MappingProxyType({key: next((name for name in ids
        if name in catalogue and name not in outputs), None)
        for key, ids in PARAMETER_IDS.items()})


def resolve_model_capabilities(catalogue, *, blink_ids=(), wing_expression_registered=False):
    """Expose scanned controls; the native wing identity replaces a browser index."""
    catalogue = _catalogue(catalogue)
    if type(wing_expression_registered) is not bool:
        raise AuthoredParameterError("Wing expression registration must be explicit.")
    declared = tuple(dict.fromkeys(name for name in _ids(blink_ids, limit=64)
        if name in catalogue))
    blinks = declared or tuple(name for name in ("ParamEyeLOpen", "ParamEyeROpen")
        if name in catalogue)
    return MappingProxyType({
        "hasBodyRig": any(name in catalogue for key in ("bodyX", "bodyY", "bodyZ")
            for name in PARAMETER_IDS[key]),
        "blinkIds": blinks,
        "wingParameterId": "Param41" if wing_expression_registered and "Param41" in catalogue else None,
    })


def apply_motion_offsets(values, catalogue, pose, idle=None, *, parameters=None,
                         physics_outputs=()):
    """Add authored speech and idle offsets once, with the original span divisors."""
    catalogue = _catalogue(catalogue)
    result = _values(values, catalogue)
    speech, resting = _pose(pose), _pose({} if idle is None else idle)
    if parameters is None:
        parameters = _resolve_admitted_motion_parameters(catalogue, physics_outputs)
    if not isinstance(parameters, Mapping) or set(parameters) != set(PARAMETER_IDS):
        raise AuthoredParameterError("Motion parameters require the complete pose-key mapping.")
    if any(name is not None and (type(name) is not str or name not in catalogue
            or name not in PARAMETER_IDS[key]) for key, name in parameters.items()):
        raise AuthoredParameterError("Motion parameters contain an unknown or mismatched Core ID.")
    selected = [name for name in parameters.values() if name is not None]
    if len(selected) != len(set(selected)):
        raise AuthoredParameterError("Motion parameters must select distinct Core IDs.")
    for key, name in parameters.items():
        if name is None:
            continue
        bounds = catalogue[name]
        divisor = 60 if key.startswith("head") else 6 if key.startswith("body") else 2
        offset = (speech[key] + resting[key]) * (bounds.maximum - bounds.minimum) / divisor
        result[name] = bounds.clamp(result[name] + offset)
    return result


def _bounds(bounds):
    if not isinstance(bounds, Mapping):
        raise AuthoredParameterError("Model-local bounds must be a mapping.")
    try:
        result = {key: _number(bounds[key]) for key in ("minX", "minY", "maxX", "maxY")}
    except KeyError:
        raise AuthoredParameterError("Complete model-local bounds are required.") from None
    if result["minX"] >= result["maxX"] or result["minY"] >= result["maxY"]:
        raise AuthoredParameterError("Model-local bounds must have positive dimensions.")
    return result


def body_lean_transform(bounds, pose, strength=1):
    """Return the Float32 column-major transform around the original low pivot."""
    bounds, pose = _bounds(bounds), _pose(pose, ("bodyX", "bodyY", "bodyZ"))
    amount = max(0, min(1, _number(strength)))
    width, height = bounds["maxX"] - bounds["minX"], bounds["maxY"] - bounds["minY"]
    pivot_x, pivot_y = (bounds["minX"] + bounds["maxX"]) / 2, bounds["minY"] + height * .12
    angle = max(-1, min(1, pose["bodyZ"])) * amount * 1.5 * math.pi / 180
    cosine, sine = math.cos(angle), math.sin(angle)
    dx = max(-1, min(1, pose["bodyX"])) * amount * width * .01
    dy = max(-1, min(1, pose["bodyY"])) * amount * height * .004
    matrix = (cosine, sine, 0, 0, -sine, cosine, 0, 0, 0, 0, 1, 0,
        pivot_x - cosine * pivot_x + sine * pivot_y + dx,
        pivot_y - sine * pivot_x - cosine * pivot_y + dy, 0, 1)
    return struct.unpack("<16f", struct.pack("<16f", *matrix))


def body_lean_margin(bounds):
    """Reserve the original model-local envelope for the unrigged body fallback."""
    bounds = _bounds(bounds)
    width, height = bounds["maxX"] - bounds["minX"], bounds["maxY"] - bounds["minY"]
    angle = 1.5 * math.pi / 180
    return MappingProxyType({
        "x": height * .88 * math.sin(angle) + width * .01 + width * (1 - math.cos(angle)),
        "y": width * .5 * math.sin(angle) + height * .004 + height * (1 - math.cos(angle)),
    })
