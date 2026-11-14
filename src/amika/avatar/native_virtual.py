"""Bounded missing-ID values kept outside every native Core allocation.

Registered virtual parameters and parts start at float32 zero. Their values are
not clamped to invented model limits; admission only bounds finite storage. Real
catalogues, geometry, capability detection and saved native parameters remain
independent. Importing this module performs no I/O or native library loading.
"""

from collections.abc import Mapping
from dataclasses import dataclass, field
import math
import struct
from types import MappingProxyType


MAX_VIRTUAL_PARAMETERS = 8192
MAX_VIRTUAL_PARTS = 16384
MAX_VIRTUAL_VALUE = 1_000_000_000.0
MAX_ID_BYTES = 256
_FLOAT = struct.Struct("<f")


class VirtualValueError(ValueError):
    """An explicit virtual namespace or detached frame failed admission."""


def _number(value):
    if type(value) not in (int, float):
        raise VirtualValueError("Virtual values must be finite numbers.")
    try:
        value = float(value)
    except OverflowError:
        raise VirtualValueError("Virtual values exceed their numeric limit.") from None
    if not math.isfinite(value) or abs(value) > MAX_VIRTUAL_VALUE:
        raise VirtualValueError("Virtual values exceed their numeric limit.")
    return value


def _float32(value):
    try:
        value = _FLOAT.unpack(_FLOAT.pack(value))[0]
    except (OverflowError, struct.error):
        raise VirtualValueError("Virtual float32 arithmetic exceeds its limit.") from None
    if not math.isfinite(value):
        raise VirtualValueError("Virtual float32 arithmetic must remain finite.")
    return value


def admit_virtual_value(value):
    """Return bounded float32 storage without applying real parameter clamps."""
    return _number(_float32(_number(value)))


def admit_virtual_ids(values, *, known_ids=(), limit=MAX_VIRTUAL_PARAMETERS):
    """Copy an explicitly supplied namespace; never invent or discover an ID."""
    if (type(limit) is not int or not 0 <= limit <= MAX_VIRTUAL_PARTS
            or type(values) not in (tuple, list) or len(values) > limit
            or type(known_ids) not in (tuple, list, frozenset, set)
            or len(known_ids) > MAX_VIRTUAL_PARTS):
        raise VirtualValueError("Virtual IDs require a bounded explicit namespace.")
    result = tuple(values)
    for identity in result:
        if type(identity) is not str or not identity or "\0" in identity:
            raise VirtualValueError("Virtual IDs must be nonempty strings without NUL.")
        try:
            if len(identity.encode("utf-8")) > MAX_ID_BYTES:
                raise VirtualValueError("Virtual IDs exceed their UTF-8 byte limit.")
        except UnicodeError:
            raise VirtualValueError("Virtual IDs must be valid UTF-8.") from None
    if len(set(result)) != len(result) or set(result).intersection(known_ids):
        raise VirtualValueError("Virtual IDs must be unique and absent from the real namespace.")
    return result


@dataclass(frozen=True)
class VirtualFrame:
    """Detached values with a registry/version fence, never native provenance."""

    parameters: Mapping
    part_opacities: Mapping
    _owner: object = field(default=None, repr=False, compare=False)
    _registry_revision: int = field(default=-1, repr=False, compare=False)
    _version: int = field(default=-1, repr=False, compare=False)


class VirtualState:
    """One explicitly registered parameter/part namespace and copied values."""

    def __init__(self, real_parameter_ids=(), real_part_ids=()):
        self._real_parameters = frozenset(admit_virtual_ids(real_parameter_ids, limit=MAX_VIRTUAL_PARTS))
        self._real_parts = frozenset(admit_virtual_ids(real_part_ids, limit=MAX_VIRTUAL_PARTS))
        self._parameters = {}
        self._parts = {}
        self._owner = object()
        self._registry_revision = 0
        self._version = 0
        self._closed = False

    def _ensure_open(self):
        if self._closed:
            raise VirtualValueError("Virtual model state is closed.")

    @property
    def parameter_ids(self):
        self._ensure_open()
        return tuple(self._parameters)

    @property
    def part_ids(self):
        self._ensure_open()
        return tuple(self._parts)

    @property
    def revision(self):
        self._ensure_open()
        return self._owner, self._registry_revision, self._version

    def validate_revision(self, revision):
        self._ensure_open()
        if (type(revision) is not tuple or len(revision) != 3 or revision[0] is not self._owner
                or any(type(value) is not int for value in revision[1:])
                or revision[1:] != (self._registry_revision, self._version)):
            raise VirtualValueError("Virtual state changed during frame admission.")

    def parameter_values(self):
        self._ensure_open()
        return MappingProxyType(dict(self._parameters))

    def part_opacities(self):
        self._ensure_open()
        return MappingProxyType(dict(self._parts))

    def register_ids(self, parameter_ids=(), part_ids=()):
        """Publish both validated batches together; repeat registrations are stable."""
        self._ensure_open()
        parameters = admit_virtual_ids(parameter_ids, known_ids=self._real_parameters)
        parts = admit_virtual_ids(part_ids, known_ids=self._real_parts, limit=MAX_VIRTUAL_PARTS)
        new_parameters = self._parameters | {name: 0.0 for name in parameters if name not in self._parameters}
        new_parts = self._parts | {name: 0.0 for name in parts if name not in self._parts}
        if len(new_parameters) > MAX_VIRTUAL_PARAMETERS or len(new_parts) > MAX_VIRTUAL_PARTS:
            raise VirtualValueError("Virtual model state exceeds its ID limit.")
        self._ensure_open()
        if new_parameters.keys() != self._parameters.keys() or new_parts.keys() != self._parts.keys():
            self._parameters, self._parts = new_parameters, new_parts
            self._registry_revision += 1
            self._version += 1
        return True

    def prepare_frame(self, parameters, parts):
        """Admit complete copied values without changing current model state."""
        self._ensure_open()
        revision, version = self._registry_revision, self._version
        if not isinstance(parameters, Mapping) or not isinstance(parts, Mapping):
            raise VirtualValueError("A complete virtual frame mapping is required.")
        if len(parameters) != len(self._parameters) or len(parts) != len(self._parts):
            raise VirtualValueError("Virtual frame IDs must match their registered namespace.")
        parameters, parts = dict(parameters), dict(parts)
        if (any(type(name) is not str for name in parameters)
                or any(type(name) is not str for name in parts)
                or parameters.keys() != self._parameters.keys() or parts.keys() != self._parts.keys()):
            raise VirtualValueError("Virtual frame IDs must match their registered namespace.")
        parameters = {name: admit_virtual_value(parameters[name]) for name in self._parameters}
        parts = {name: admit_virtual_value(parts[name]) for name in self._parts}
        self._ensure_open()
        if (revision, version) != (self._registry_revision, self._version):
            raise VirtualValueError("Virtual state changed during frame admission.")
        return VirtualFrame(MappingProxyType(parameters), MappingProxyType(parts),
                            self._owner, revision, version)

    def validate_frame(self, frame, *, allow_older_values=False):
        """Re-admit even constructed or mutated DTOs before any state publication."""
        self._ensure_open()
        if (type(allow_older_values) is not bool
                or type(frame) is not VirtualFrame or frame._owner is not self._owner
                or type(frame._registry_revision) is not int
                or frame._registry_revision != self._registry_revision
                or type(frame._version) is not int or frame._version < 0
                or frame._version > self._version
                or (not allow_older_values and frame._version != self._version)):
            raise VirtualValueError("Virtual frame ownership or revision changed.")
        return self.prepare_frame(frame.parameters, frame.part_opacities)

    def commit_frame(self, frame):
        """Commit only a freshly validated frame from this unchanged state."""
        frame = self.validate_frame(frame)
        self._parameters, self._parts = dict(frame.parameters), dict(frame.part_opacities)
        self._version += 1

    def snapshot(self):
        return self.prepare_frame(self._parameters, self._parts)

    def restore(self, frame):
        """Explicit rollback accepts older values only for the same registry."""
        frame = self.validate_frame(frame, allow_older_values=True)
        self.commit_frame(frame)

    def set_parameter(self, identity, value, weight=1.0):
        self._ensure_open()
        if type(identity) is not str or identity not in self._parameters:
            raise VirtualValueError("Virtual parameter is not registered.")
        value, weight = admit_virtual_value(value), admit_virtual_value(weight)
        previous = self._parameters[identity]
        result = value if weight == 1.0 else _float32(
            _float32(previous * _float32(1.0 - weight)) + _float32(value * weight))
        frame = self.prepare_frame(self._parameters | {identity: admit_virtual_value(result)}, self._parts)
        self.commit_frame(frame)

    def add_parameter(self, identity, value, weight=1.0):
        self._ensure_open()
        if type(identity) is not str or identity not in self._parameters:
            raise VirtualValueError("Virtual parameter is not registered.")
        value, weight = admit_virtual_value(value), admit_virtual_value(weight)
        self.set_parameter(identity, admit_virtual_value(_float32(
            self._parameters[identity] + _float32(value * weight))))

    def multiply_parameter(self, identity, value, weight=1.0):
        self._ensure_open()
        if type(identity) is not str or identity not in self._parameters:
            raise VirtualValueError("Virtual parameter is not registered.")
        value, weight = admit_virtual_value(value), admit_virtual_value(weight)
        factor = _float32(1.0 + _float32(_float32(value - 1.0) * weight))
        self.set_parameter(identity, admit_virtual_value(_float32(self._parameters[identity] * factor)))

    def set_part_opacity(self, identity, value):
        self._ensure_open()
        if type(identity) is not str or identity not in self._parts:
            raise VirtualValueError("Virtual part is not registered.")
        self.commit_frame(self.prepare_frame(self._parameters,
            self._parts | {identity: admit_virtual_value(value)}))

    def close(self):
        self._closed = True
        self._parameters, self._parts = {}, {}
        self._owner = None
        self._registry_revision += 1
        self._version += 1
