"""Immutable commands and value-free lifecycle events for native controls."""

from dataclasses import dataclass, field
from types import MappingProxyType
from collections.abc import Mapping


def freeze(value):
    if isinstance(value, Mapping):
        return MappingProxyType({key: freeze(item) for key, item in value.items()})
    if isinstance(value, (list, tuple)):
        return tuple(freeze(item) for item in value)
    if isinstance(value, (str, int, float, bool, bytes, type(None))):
        return value
    raise TypeError("Command payload contains an unsupported mutable value.")


@dataclass(frozen=True)
class Command:
    operation: str
    command_id: str
    generation: int = 0
    payload: Mapping = field(default_factory=dict, repr=False)

    def __post_init__(self):
        object.__setattr__(self, "payload", freeze(self.payload))


@dataclass(frozen=True)
class Event:
    component: str
    state: str
    generation: int = 0
    code: str | None = None
