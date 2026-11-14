"""Default-centered authored torso follow and idle additions before physics."""

from collections.abc import Mapping
from dataclasses import dataclass
import math
from threading import get_ident
from types import MappingProxyType

from .authored_parameters import AuthoredParameterError, _ids, _number, _pose, _values
from .authored_catalogue import authored_catalogue as _catalogue


BODY_IDS = MappingProxyType({
    "bodyX": (("ParamBodyAngleX", "ParamBodyX"), "ParamAngleX"),
    "bodyY": (("ParamBodyAngleY", "ParamBodyY"), "ParamAngleY"),
    "bodyZ": (("ParamBodyAngleZ",), "ParamAngleZ"),
})


@dataclass(frozen=True)
class BodyParameter:
    body: str
    head: str


def resolve_physics_body_parameters(catalogue, physics_outputs=()):
    """Only a scanned head and an actual physics-output torso form a control."""
    catalogue = _catalogue(catalogue)
    outputs = set(_ids(physics_outputs))
    parameters = {}
    for key, (candidates, head) in BODY_IDS.items():
        body = next((name for name in candidates if name in catalogue and name in outputs), None)
        parameters[key] = BodyParameter(body, head) if body is not None and head in catalogue else None
    return MappingProxyType(parameters)


def _parameters(parameters, catalogue):
    if not isinstance(parameters, Mapping) or any(key not in BODY_IDS for key in parameters):
        raise AuthoredParameterError("Physics-body parameters require known body pose keys.")
    for key, controls in parameters.items():
        if controls is not None and (not isinstance(controls, BodyParameter)
                or type(controls.body) is not str or type(controls.head) is not str
                or controls.body not in catalogue or controls.head not in catalogue
                or controls.body not in BODY_IDS[key][0] or controls.head != BODY_IDS[key][1]):
            raise AuthoredParameterError("Physics-body parameters contain unknown or mismatched Core controls.")
    return parameters


def _body_range(bounds, key):
    extent = 10 if key == "bodyZ" else 20
    center = bounds.clamp(bounds.default)
    return max(bounds.minimum, center - extent), min(bounds.maximum, center + extent)


class BodyMotionController:
    """Smooth additive torso offsets on each fresh caller frame, never saved idle."""

    def __init__(self, catalogue, physics_body_ids=()):
        self.catalogue = _catalogue(catalogue)
        self.parameters = resolve_physics_body_parameters(self.catalogue, physics_body_ids)
        self._thread = get_ident()
        self._offsets = {}

    @property
    def offsets(self):
        return MappingProxyType(dict(self._offsets))

    def _owner(self):
        if get_ident() != self._thread:
            raise AuthoredParameterError("Body controller belongs to another thread.")

    def reset(self):
        self._owner()
        self._offsets = {}

    def update(self, values, pose=None, delta=0, *, enabled=True, strength=1):
        self._owner()
        result = _values(values, self.catalogue)
        pose = _pose({} if pose is None else pose, BODY_IDS)
        delta, strength = _number(delta), _number(strength)
        if type(enabled) is not bool:
            raise AuthoredParameterError("Body gesture enablement must be explicit.")
        alpha = 1 - math.exp(-max(0, min(.1, delta)) / .18)
        strength = max(0, min(2, strength)) if enabled else 0
        offsets = dict(self._offsets)
        for key, controls in self.parameters.items():
            if controls is None:
                continue
            body, head = self.catalogue[controls.body], self.catalogue[controls.head]
            if body.minimum >= body.maximum:
                continue
            baseline = result[controls.body]
            minimum, maximum = _body_range(body, key)
            follow = (result[controls.head] - head.default) / 3
            target = max(minimum, min(maximum, baseline + follow + pose[key] * 5 * strength)) - baseline
            offset = offsets.get(key, 0)
            offsets[key] = offset + (target - offset) * alpha
            result[controls.body] = max(minimum, min(maximum, baseline + offsets[key]))
        self._offsets = offsets
        return result


def apply_idle_physics_body_offsets(values, catalogue, body_parameters=None, idle=None):
    """Add authored bank torso pose only; synthetic tracking stays outside this layer."""
    catalogue = _catalogue(catalogue)
    result = _values(values, catalogue)
    idle = _pose({} if idle is None else idle, BODY_IDS)
    parameters = _parameters({} if body_parameters is None else body_parameters, catalogue)
    for key, controls in parameters.items():
        if controls is None:
            continue
        bounds = catalogue[controls.body]
        if bounds.minimum >= bounds.maximum:
            continue
        minimum, maximum = _body_range(bounds, key)
        result[controls.body] = max(minimum, min(maximum, result[controls.body] + idle[key] * 5))
    return result
