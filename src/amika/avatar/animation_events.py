"""Bounded motion commands and painted animation events, without native work.

Event strings are opaque model data. Admission never evaluates them, discovers
assets, or imports user state. Private motion ownership proofs stay in the child.
"""

from collections.abc import Mapping
from dataclasses import dataclass, field
import json
import math
import re


MAX_COUNTER = 0x7fffffff
MAX_EVENTS = 256
MAX_BATCH_BYTES = 64 * 1024
MAX_TIME = 1_000_000_000.0
MAX_STATE_VALUE = float.fromhex("0x1.fffffep+127")


class AnimationWireError(ValueError):
    def __init__(self):
        super().__init__("invalid_animation_event")


def _counter(value):
    if type(value) is not int or not 1 <= value <= MAX_COUNTER:
        raise AnimationWireError()
    return value


def _number(value, low, high):
    if type(value) not in (int, float):
        raise AnimationWireError()
    try:
        result = float(value)
    except OverflowError:
        raise AnimationWireError() from None
    if not math.isfinite(result) or not low <= result <= high:
        raise AnimationWireError()
    return result


def _text(value, limit=256, *, empty=False):
    if type(value) is not str or "\0" in value or not empty and not value:
        raise AnimationWireError()
    try:
        size = len(value.encode("utf-8"))
    except UnicodeError:
        raise AnimationWireError() from None
    if size > limit:
        raise AnimationWireError()
    return value


def _track(value):
    if type(value) is not str or value not in ("idle", "action"):
        raise AnimationWireError()
    return value


def _identity(value):
    if type(value) is not str or re.fullmatch(r"[A-Za-z0-9_.:-]{1,64}", value) is None:
        raise AnimationWireError()
    return value


@dataclass(frozen=True)
class MotionHandle:
    model_session: int
    track: str
    generation: int
    _owner: object = field(default=None, repr=False, compare=False)

    def __post_init__(self):
        _counter(self.model_session)
        _track(self.track)
        _counter(self.generation)


def motion_handle(value):
    if type(value) is MotionHandle:
        return MotionHandle(value.model_session, value.track, value.generation, value._owner)
    if type(value) is not dict or set(value) != {"model_session", "track", "generation"}:
        raise AnimationWireError()
    return MotionHandle(value["model_session"], value["track"], value["generation"])


def motion_handle_to_wire(handle):
    handle = motion_handle(handle)
    return {"model_session": handle.model_session, "track": handle.track,
        "generation": handle.generation}


def motion_start_options(data):
    if type(data) is not dict or set(data) != {
            "model_session", "group", "index", "track", "loop", "weight"}:
        raise AnimationWireError()
    if type(data["index"]) is not int or not 0 <= data["index"] <= 63:
        raise AnimationWireError()
    if data["loop"] is not None and type(data["loop"]) is not bool:
        raise AnimationWireError()
    return {"model_session": _counter(data["model_session"]),
        "group": _text(data["group"]), "index": data["index"],
        "track": _track(data["track"]), "loop": data["loop"],
        "weight": _number(data["weight"], 0, 1)}


def motion_cancel_options(data):
    if type(data) is not dict or set(data) != {
            "model_session", "track", "generation", "fade_out"}:
        raise AnimationWireError()
    return motion_handle_to_wire({key: data[key] for key in
        ("model_session", "track", "generation")}) | {
        "fade_out": _number(data["fade_out"], 0, 3600)}


def motion_ack(data, *, start):
    if type(start) is not bool or type(data) is not dict or set(data) != {
            "id", "accepted", "model_session", "track", "generation"}:
        raise AnimationWireError()
    if type(data["accepted"]) is not bool:
        raise AnimationWireError()
    generation = data["generation"]
    if start and not data["accepted"]:
        if generation is not None:
            raise AnimationWireError()
    else:
        _counter(generation)
    return {"id": _identity(data["id"]), "accepted": data["accepted"],
        "model_session": _counter(data["model_session"]),
        "track": _track(data["track"]), "generation": generation}


def animation_event(data):
    if type(data) is not dict or set(data) != {
            "kind", "track", "generation", "time", "value", "reason"}:
        raise AnimationWireError()
    kind = data["kind"]
    if type(kind) is not str or kind not in ("began", "user", "finished"):
        raise AnimationWireError()
    value, reason = data["value"], data["reason"]
    if kind == "user":
        value = _text(value, MAX_BATCH_BYTES, empty=True)
    elif value is not None:
        raise AnimationWireError()
    if kind == "finished":
        if type(reason) is not str or reason not in ("natural", "loop"):
            raise AnimationWireError()
    elif reason is not None:
        raise AnimationWireError()
    return {"kind": kind, "track": _track(data["track"]),
        "generation": _counter(data["generation"]),
        "time": _number(data["time"], 0, MAX_TIME), "value": value, "reason": reason}


def animation_batch(data):
    if type(data) is not dict or set(data) != {
            "model_session", "frame_generation", "sequence", "events"}:
        raise AnimationWireError()
    events = data["events"]
    if type(events) not in (tuple, list) or not 1 <= len(events) <= MAX_EVENTS:
        raise AnimationWireError()
    result = {"model_session": _counter(data["model_session"]),
        "frame_generation": _counter(data["frame_generation"]),
        "sequence": _counter(data["sequence"]),
        "events": [animation_event(value) for value in events]}
    try:
        raw = json.dumps(result, allow_nan=False, ensure_ascii=False,
            separators=(",", ":")).encode("utf-8")
    except (ValueError, TypeError, UnicodeError, RecursionError):
        raise AnimationWireError() from None
    if len(raw) > MAX_BATCH_BYTES:
        raise AnimationWireError()
    return result


def notifications_to_batch(notifications, *, model_session, frame_generation, sequence):
    """Convert already-owned notifications without serializing private proofs."""
    if type(notifications) is not tuple or not 1 <= len(notifications) <= MAX_EVENTS:
        raise AnimationWireError()
    events = []
    for notification in notifications:
        try:
            events.append({"kind": notification.kind, "track": notification.token.track,
                "generation": notification.token.generation, "time": notification.time,
                "value": notification.value, "reason": notification.reason})
        except AttributeError:
            raise AnimationWireError() from None
    return animation_batch({"model_session": model_session,
        "frame_generation": frame_generation, "sequence": sequence, "events": events})


class ActiveAnimationRelay:
    """Rebase painted child batches after activation without coalescing events."""

    def __init__(self, model_session):
        self.model_session = _counter(model_session)
        self._source_sequence = self._frame_generation = self._sequence = 0

    def forward(self, payload, *, active):
        if type(active) is not bool:
            raise AnimationWireError()
        value = animation_batch(payload)
        if (value["model_session"] != self.model_session
                or value["sequence"] != self._source_sequence + 1
                or value["frame_generation"] <= self._frame_generation):
            raise AnimationWireError()
        sequence = _counter(self._sequence + 1) if active else self._sequence
        self._source_sequence = value["sequence"]
        self._frame_generation = value["frame_generation"]
        if not active:
            return None
        self._sequence = sequence
        value["sequence"] = sequence
        return value


def virtual_state_sample(data):
    if type(data) is not dict or set(data) != {"parameters", "parts"}:
        raise AnimationWireError()
    result = {}
    for group in ("parameters", "parts"):
        values = data[group]
        if not isinstance(values, Mapping) or len(values) > 32:
            raise AnimationWireError()
        result[group] = {_text(name): _number(value, -MAX_STATE_VALUE, MAX_STATE_VALUE)
            for name, value in values.items()}
    return result
