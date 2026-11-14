"""Detached catalogue bounds for owned authored offset composition.

Ordinary mappings keep the full public motion-catalogue admission on every
call. A prepared token refers only to immutable primitive bounds in a private
weak sidecar; caller attributes and mutable parameter objects confer no trust.
"""

from collections.abc import Mapping
from types import MappingProxyType
from typing import NamedTuple
from weakref import WeakKeyDictionary

from .native_motion import (
    MAX_PARAMETERS, MotionValidationError, ParameterRange,
    _catalogue as _motion_catalogue, _identifier,
)


class _PreparedCatalogue:
    __slots__ = ("__weakref__",)


class _PreparedRange(NamedTuple):
    minimum: float
    maximum: float
    default: float

    def clamp(self, value):
        return max(self.minimum, min(self.maximum, value))


_prepared_catalogues = WeakKeyDictionary()


def prepare_authored_catalogue(catalogue):
    """Copy explicitly selected bounds once, without retaining caller state."""
    if not isinstance(catalogue, Mapping) or len(catalogue) > MAX_PARAMETERS:
        raise MotionValidationError("A bounded Core parameter catalogue is required.")
    bounds = {}
    for index, (name, parameter) in enumerate(catalogue.items()):
        if index >= MAX_PARAMETERS:
            raise MotionValidationError("A bounded Core parameter catalogue is required.")
        if type(name) is not str:
            raise MotionValidationError("Prepared parameters must use primitive string IDs.")
        name = _identifier(name)
        if name in bounds:
            raise MotionValidationError("Prepared parameters must have unique IDs.")
        try:
            limits = ParameterRange(parameter.minimum, parameter.maximum, parameter.default)
        except AttributeError as error:
            raise MotionValidationError("Core parameters must expose minimum/maximum/default.") from error
        bounds[name] = _PreparedRange(limits.minimum, limits.maximum, limits.default)
    token = _PreparedCatalogue()
    _prepared_catalogues[token] = MappingProxyType(bounds)
    return token


def authored_catalogue(catalogue):
    """Admit public mappings or resolve an exact privately registered token."""
    if type(catalogue) is _PreparedCatalogue:
        bounds = _prepared_catalogues.get(catalogue)
        if bounds is None:
            raise MotionValidationError("The prepared authored catalogue is not admitted.")
        return bounds
    return _motion_catalogue(catalogue)
