"""Deterministic native frame scenarios and bounded source/frozen witnesses.

This module does not load a model, advance an animation, capture pixels or use
Qt. Matching reports establish repeatability of the selected native diagnostic;
they do not establish visual parity with the reference application.
"""

from dataclasses import dataclass
import math
import re


FRAME_HZ = 60
SAMPLE_RATE = 16_000
VOICE_FRAMES = 16_000
PAUSE_MS = 200
MAX_MISMATCHES = 32
_MAX_NODES = 8192
_MAX_DEPTH = 8
_MAX_CONTAINER = 64
_MAX_COUNTER = 2**63 - 1
_SHA256 = re.compile(r"[0-9a-f]{64}\Z")
_SYMBOL = re.compile(r"[A-Za-z0-9_-]{1,64}\Z")
_MISSING = object()


@dataclass(frozen=True)
class FrameStep:
    tick: int
    label: str
    operation: str
    frames: int = 0


FRAME_STEPS = (
    FrameStep(0, "neutral", "none"),
    FrameStep(12, "expression", "expression"),
    FrameStep(30, "expression-ready", "none"),
    FrameStep(31, "pending", "begin"),
    FrameStep(42, "leading", "position", 1600),
    FrameStep(60, "voice", "position", 7200),
    FrameStep(168, "stalled", "none"),
    FrameStep(180, "resumed", "position", 12800),
    FrameStep(192, "final-pause", "position", 19200),
    FrameStep(204, "undrained", "position", 22400),
    FrameStep(216, "drained", "drain", 22400),
    FrameStep(252, "after-drain", "none"),
    FrameStep(270, "cancel-pending", "begin"),
    FrameStep(282, "cancel-voice", "position", 7200),
    FrameStep(288, "muted", "cancel"),
    FrameStep(318, "after-mute", "none"),
    FrameStep(330, "half", "half"),
    FrameStep(348, "full", "full"),
)


def _integer(value, minimum=0, maximum=_MAX_COUNTER):
    return type(value) is int and minimum <= value <= maximum


def _number(value, minimum=-1e9, maximum=1e9):
    # Check bounds before isfinite: converting an arbitrarily large int to a
    # float could raise OverflowError, and bool is not a JSON measurement.
    return (type(value) in (int, float) and minimum <= value <= maximum
        and math.isfinite(value))


def _hash(value):
    return type(value) is str and _SHA256.fullmatch(value) is not None


def _size(value):
    return (type(value) is list and len(value) == 2
        and all(_integer(item, 1, 8192) for item in value))


def _json_tree(value):
    """Bound work and reject custom hooks before reading or comparing fields."""
    pending, nodes = [(value, 0)], 0
    while pending:
        item, depth = pending.pop()
        nodes += 1
        if nodes > _MAX_NODES or depth > _MAX_DEPTH:
            return False
        kind = type(item)
        if kind is dict:
            if (len(item) > _MAX_CONTAINER or any(type(key) is not str
                    or len(key) > 128 for key in item)):
                return False
            pending.extend((entry, depth + 1) for entry in item.values())
        elif kind is list:
            if len(item) > _MAX_CONTAINER:
                return False
            pending.extend((entry, depth + 1) for entry in item)
        elif kind is str:
            if len(item) > 4096:
                return False
        elif kind is int:
            if not -_MAX_COUNTER <= item <= _MAX_COUNTER:
                return False
        elif kind is float:
            if not math.isfinite(item):
                return False
        elif item is not None and kind is not bool:
            return False
    return True


class _Issues:
    def __init__(self):
        self.failed = False
        self.items = []

    def add(self, field, reason):
        self.failed = True
        if len(self.items) < MAX_MISMATCHES:
            self.items.append({"field": field, "reason": reason})


class _Admission:
    def __init__(self, issues, prefix):
        self.issues, self.prefix = issues, prefix
        self.valid, self.values = True, {}

    def reject(self, field, reason="invalid"):
        self.valid = False
        self.issues.add(f"{self.prefix}.{field}", reason)

    def field(self, document, name, check, *, prefix=""):
        path = f"{prefix}.{name}" if prefix else name
        value = document.get(name, _MISSING)
        if value is _MISSING:
            self.reject(path, "missing")
            return _MISSING
        if not check(value):
            self.reject(path)
            return _MISSING
        self.values[path] = tuple(value) if type(value) is list else value
        return value

    def mapping(self, document, name, *, prefix=""):
        path = f"{prefix}.{name}" if prefix else name
        value = document.get(name, _MISSING)
        if type(value) is not dict:
            self.reject(path, "missing" if value is _MISSING else "invalid")
            return None
        return value


def _framing(admission, frame):
    framing = admission.mapping(frame, "framing")
    if framing is None:
        return
    preset = admission.field(framing, "preset", lambda v: type(v) is str
        and v in ("with-wings", "without-wings"), prefix="framing")
    show_wings = admission.field(framing, "show_wings", lambda v: type(v) is bool,
        prefix="framing")
    if (preset is not _MISSING and show_wings is not _MISSING
            and preset != ("with-wings" if show_wings else "without-wings")):
        admission.reject("framing.preset", "inconsistent")
    admission.field(framing, "body_mode", lambda v: type(v) is str
        and v in ("full", "half"), prefix="framing")
    for name in ("has_body_rig", "wing_parameter_available"):
        admission.field(framing, name, lambda v: type(v) is bool, prefix="framing")
    admission.field(framing, "hidden_part_count", lambda v: _integer(v, 0, 16_384),
        prefix="framing")
    for name in ("rest_bounds", "fit_bounds"):
        bounds = admission.mapping(framing, name, prefix="framing")
        if bounds is None:
            continue
        values = [admission.field(bounds, axis, _number, prefix=f"framing.{name}")
            for axis in ("minX", "maxX", "minY", "maxY")]
        if (all(value is not _MISSING for value in values)
                and (values[0] >= values[1] or values[2] >= values[3])):
            admission.reject(f"framing.{name}", "degenerate")
    admission.field(framing, "padding", lambda v: _number(v, 0, .45), prefix="framing")
    for name in ("canvas_aspect", "scale_x", "scale_y"):
        admission.field(framing, name, lambda v: _number(v, 0) and v > 0,
            prefix="framing")
    for name in ("translate_x", "translate_y"):
        admission.field(framing, name, _number, prefix="framing")


def _frame(issues, side, index, document, previous_generation):
    admission = _Admission(issues, f"{side}.frames[{index}]")
    if type(document) is not dict:
        issues.add(admission.prefix, "invalid")
        return None, previous_generation
    step = FRAME_STEPS[index]
    admission.field(document, "label", lambda v: type(v) is str and v == step.label)
    admission.field(document, "tick", lambda v: type(v) is int and v == step.tick)
    generation = admission.field(document, "generation", lambda v: _integer(v, 1))
    if generation is not _MISSING:
        if generation <= previous_generation:
            admission.reject("generation", "out_of_order")
        previous_generation = max(previous_generation, generation)
    size = admission.field(document, "logical_size", _size)
    if size is not _MISSING and size != ([521, 713] if step.label == "half" else [420, 620]):
        admission.reject("logical_size", "unexpected_size")
    for name in ("speech_time", "voice_position"):
        admission.field(document, name, lambda v: _number(v, 0))
    admission.field(document, "speaking", lambda v: type(v) is bool)
    for name in ("parameter_sha256", "part_sha256", "drawable_sha256",
            "rgba_sha256", "eager_rgba_sha256"):
        admission.field(document, name, _hash)
    rgba, eager = (admission.values.get(name) for name in ("rgba_sha256", "eager_rgba_sha256"))
    if rgba is not None and eager is not None and rgba != eager:
        admission.reject("eager_rgba_sha256", "capture_mismatch")
    admission.field(document, "projection", lambda v: type(v) is list
        and len(v) == 16 and all(_number(item) for item in v))
    for name in ("evaluation_unchanged", "capture_generation_unchanged"):
        admission.field(document, name, lambda v: v is True)
    comic = admission.mapping(document, "comic")
    if comic is not None:
        admission.field(comic, "symbol", lambda v: v is None or type(v) is str
            and _SYMBOL.fullmatch(v) is not None, prefix="comic")
        admission.field(comic, "alpha", lambda v: _number(v, 0, 1), prefix="comic")
        for name in ("x", "y"):
            admission.field(comic, name, _number, prefix="comic")
        admission.field(comic, "size", lambda v: _number(v, 0), prefix="comic")
    _framing(admission, document)
    return admission.values if admission.valid else None, previous_generation


def _report(issues, side, document):
    empty = (None, [None] * len(FRAME_STEPS))
    if type(document) is not dict or not _json_tree(document):
        issues.add(side, "invalid_json")
        return empty
    admission = _Admission(issues, side)
    admission.field(document, "valid", lambda v: v is True)
    admission.field(document, "seed", lambda v: _integer(v, 0, 0xffffffff))
    for name in ("model_sha256", "core_sha256", "bank_digest"):
        admission.field(document, name, _hash)
    admission.field(document, "logical_size", _size)
    frames = document.get("frames", _MISSING)
    if type(frames) is not list:
        admission.reject("frames", "missing" if frames is _MISSING else "invalid")
        return admission.values, empty[1]
    if len(frames) != len(FRAME_STEPS):
        admission.reject("frames", "wrong_count")
    admitted, previous = [], 0
    for index in range(len(FRAME_STEPS)):
        if index >= len(frames):
            issues.add(f"{side}.frames[{index}]", "missing")
            admitted.append(None)
            continue
        frame, previous = _frame(issues, side, index, frames[index], previous)
        admitted.append(frame)
    return admission.values, admitted


def _compare(issues, prefix, left, right):
    equal = True
    for field, value in left.items():
        if field in right and value != right[field]:
            issues.add(f"{prefix}.{field}" if prefix else field, "different")
            equal = False
    return equal


def compare_frame_reports(left, right):
    """Admit and exactly compare required fields; emit no supplied values.

    Optional fields are bounded JSON and otherwise ignored. Paths and reasons
    in the result are fixed schema labels, never filenames or supplied keys.
    Fully admitted matching frame pairs count even when metadata differs.
    """
    issues = _Issues()
    left_meta, left_frames = _report(issues, "left", left)
    right_meta, right_frames = _report(issues, "right", right)
    if left_meta is not None and right_meta is not None:
        _compare(issues, "", left_meta, right_meta)
    matched = 0
    for index, (first, second) in enumerate(zip(left_frames, right_frames)):
        if first is not None and second is not None:
            if _compare(issues, f"frames[{index}]", first, second):
                matched += 1
    return {"valid": not issues.failed, "matched_frames": matched,
        "mismatches": issues.items}
