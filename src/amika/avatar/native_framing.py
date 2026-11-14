"""Native overlay fit, explicitly selected parts and unrigged body lean.

Only copied evaluated frames and the supplied Core catalogue are inspected.
Capturing a rest preset never advances Core or an animation controller. The
owner supplies each rest pose explicitly before animation, then reuses stable
bounds across frames and repaints.
"""

from collections.abc import Mapping, Sequence
from decimal import Decimal, ROUND_HALF_UP
import math
import struct
from types import MappingProxyType

from .authored_parameters import body_lean_margin, body_lean_transform, resolve_model_capabilities
from .native_motion import _catalogue, _identifier


MAX_DRAWABLES = 4096
MAX_VERTICES = 1_048_576
MAX_PARTS = 16_384
WITCH_HALF_BODY_PARTS = ("Part29", "Part30", "Part74")
DEFAULT_BOUNDS = MappingProxyType({"minX": -.5025, "maxX": .5014,
    "minY": -.1851, "maxY": .6358})
EMPTY_REST_BOUNDS = MappingProxyType({"minX": -.5, "maxX": .5,
    "minY": -.2, "maxY": .65})
DEFAULT_FRAMING = MappingProxyType({"padding": .04, "scaleMultiplier": 1.,
    "offsetX": 0., "offsetY": 0., "motionMargin": MappingProxyType({
        "left": .016, "right": .016, "top": .022, "bottom": .010})})


class NativeFramingError(ValueError):
    """A frame or explicit overlay selection cannot be fitted safely."""


def _number(value, label, *, minimum=-1e9, maximum=1e9):
    if type(value) not in (int, float):
        raise NativeFramingError(f"{label} requires a finite number.")
    try:
        value = float(value)
    except OverflowError:
        raise NativeFramingError(f"{label} exceeds its limits.") from None
    if not math.isfinite(value) or not minimum <= value <= maximum:
        raise NativeFramingError(f"{label} exceeds its limits.")
    return value


def _float32(value):
    try:
        result = struct.unpack("<f", struct.pack("<f", value))[0]
    except (OverflowError, struct.error):
        raise NativeFramingError("The projection exceeds float32 limits.") from None
    if not math.isfinite(result):
        raise NativeFramingError("The projection must remain finite.")
    return result


def _sequence(values, limit, label):
    if (not isinstance(values, Sequence) or isinstance(values, (str, bytes, bytearray))
            or len(values) > limit):
        raise NativeFramingError(f"{label} requires a bounded sequence.")
    return values


def _bounds(values):
    if not isinstance(values, Mapping):
        raise NativeFramingError("Model bounds require a mapping.")
    try:
        result = {name: _number(values[name], "Model bound")
            for name in ("minX", "maxX", "minY", "maxY")}
    except KeyError:
        raise NativeFramingError("Model bounds require all four extremes.") from None
    if result["minX"] >= result["maxX"] or result["minY"] >= result["maxY"]:
        raise NativeFramingError("Model bounds require positive dimensions.")
    return MappingProxyType(result)


def _config(values):
    if values is None:
        return DEFAULT_FRAMING
    if not isinstance(values, Mapping) or set(values) - set(DEFAULT_FRAMING):
        raise NativeFramingError("Overlay framing contains unknown fields.")
    result = {key: _number(values.get(key, DEFAULT_FRAMING[key]), key,
        minimum=low, maximum=high) for key, low, high in (
            ("padding", 0, .45), ("scaleMultiplier", .01, 10),
            ("offsetX", -2, 2), ("offsetY", -2, 2))}
    margin = values.get("motionMargin", DEFAULT_FRAMING["motionMargin"])
    if not isinstance(margin, Mapping) or set(margin) - set(DEFAULT_FRAMING["motionMargin"]):
        raise NativeFramingError("Motion margins contain unknown fields.")
    # The original supplies missing fields in an explicit margin object as zero.
    result["motionMargin"] = MappingProxyType({key: _number(margin.get(key, 0),
        "Motion margin", minimum=0, maximum=100)
        for key in DEFAULT_FRAMING["motionMargin"]})
    return MappingProxyType(result)


def _drawables(frame):
    return _sequence(getattr(frame, "drawables", frame), MAX_DRAWABLES, "Drawables")


def visible_bounds(frame, *, fallback=DEFAULT_BOUNDS, rounded=False):
    """Measure opacity > .01 and Core-visible meshes, preserving reference order."""
    fallback = _bounds(fallback)
    if type(rounded) is not bool:
        raise NativeFramingError("Rest-bound rounding must be boolean.")
    left = bottom = math.inf
    right = top = -math.inf
    extremes = {key: "" for key in ("minXMesh", "maxXMesh", "minYMesh", "maxYMesh")}
    vertices_seen = 0
    for drawable in _drawables(frame):
        try:
            identity = _identifier(drawable.id)
            opacity = _number(drawable.opacity, "Drawable opacity", minimum=0, maximum=1)
            flags = drawable.dynamic_flags
            vertices = _sequence(drawable.vertices, 65_536, "Drawable vertices")
        except AttributeError:
            raise NativeFramingError("Complete immutable drawable snapshots are required.") from None
        if type(flags) is not int or not 0 <= flags <= 255:
            raise NativeFramingError("Drawable visibility flags exceed their limits.")
        vertices_seen += len(vertices)
        if vertices_seen > MAX_VERTICES:
            raise NativeFramingError("Drawable vertices exceed the aggregate limit.")
        if opacity <= .01 or not flags & 1:
            continue
        for point in vertices:
            if len(_sequence(point, 2, "Vertex")) != 2:
                raise NativeFramingError("A vertex requires two coordinates.")
            x, y = (_number(value, "Vertex coordinate") for value in point)
            if x < left:
                left, extremes["minXMesh"] = x, identity
            if x > right:
                right, extremes["maxXMesh"] = x, identity
            if y < bottom:
                bottom, extremes["minYMesh"] = y, identity
            if y > top:
                top, extremes["maxYMesh"] = y, identity
    if not math.isfinite(left) or left >= right or bottom >= top:
        result = dict(fallback)
        extremes = {key: "" for key in extremes}
    else:
        result = {"minX": left, "maxX": right, "minY": bottom, "maxY": top}
        if rounded:
            # The original overlay rest catalogue retains four decimal places.
            rounded_result = {key: float(Decimal.from_float(value).quantize(
                Decimal("0.0001"), rounding=ROUND_HALF_UP)) for key, value in result.items()}
            if rounded_result["minX"] < rounded_result["maxX"] and rounded_result["minY"] < rounded_result["maxY"]:
                result = rounded_result
    return MappingProxyType({**result, "extremes": MappingProxyType(extremes)})


def multiply_matrices(left, right):
    """Return column-major left*right, rounding each sum like Cubism float32."""
    left, right = (_sequence(matrix, 16, "Projection") for matrix in (left, right))
    if len(left) != 16 or len(right) != 16:
        raise NativeFramingError("A projection requires sixteen elements.")
    left, right = (tuple(_number(value, "Projection element") for value in matrix)
        for matrix in (left, right))
    result = []
    for column in range(4):
        for row in range(4):
            value = 0.
            for index in range(4):
                value = _float32(value + right[index + column * 4] * left[row + index * 4])
            result.append(value)
    return tuple(result)


class NativeFraming:
    """Stable overlay projection with explicit model-specific controls.

    ``profile='witch'`` is an owner-selected profile, never inferred from a
    parameter name. Only that profile's selected half-body mode hides its three
    lower-leg parts. The default reference configuration leaves those parts
    visible. Wing selection requires the admitted wing expression and Param41.
    """

    def __init__(self, catalogue, parts=(), *, expression_names=(), profile="standard",
                 show_wings=True, body_mode="full", config=None):
        self.catalogue = _catalogue(catalogue)
        parts = _sequence(parts, MAX_PARTS, "Parts")
        self.parts = tuple(_identifier(getattr(part, "id", part)) for part in parts)
        if len(set(self.parts)) != len(self.parts):
            raise NativeFramingError("Part IDs must be unique.")
        names = tuple(_identifier(name) for name in _sequence(expression_names, 64, "Expressions"))
        if type(profile) is not str or profile not in ("standard", "witch"):
            raise NativeFramingError("Select a standard or explicit Witch profile.")
        self.profile = profile
        self.capabilities = resolve_model_capabilities(self.catalogue,
            wing_expression_registered="翅膀" in names)
        self._rest_bounds = {}
        self._speech_bounds = None
        self._summary = MappingProxyType({})
        self.configure(show_wings=show_wings, body_mode=body_mode, config=config)

    @property
    def preset(self):
        return "with-wings" if self.show_wings else "without-wings"

    @property
    def parameter_overrides(self):
        identity = self.capabilities["wingParameterId"]
        return MappingProxyType({} if identity is None else {
            identity: self.catalogue[identity].clamp(0. if self.show_wings else 1.)})

    @property
    def part_overrides(self):
        hidden = WITCH_HALF_BODY_PARTS if self.profile == "witch" and self.body_mode == "half" else ()
        return MappingProxyType({name: 0. for name in hidden if name in self.parts})

    @property
    def speech_bounds(self):
        return self._speech_bounds or self._bounds_for_current()

    @property
    def summary(self):
        return self._summary

    def configure(self, *, show_wings=None, body_mode=None, config=None):
        show_wings = getattr(self, "show_wings", True) if show_wings is None else show_wings
        body_mode = getattr(self, "body_mode", "full") if body_mode is None else body_mode
        if type(show_wings) is not bool or type(body_mode) is not str or body_mode not in ("full", "half"):
            raise NativeFramingError("Overlay wings and body mode require explicit valid selections.")
        admitted = getattr(self, "config", DEFAULT_FRAMING) if config is None else _config(config)
        self.show_wings, self.body_mode, self.config = show_wings, body_mode, admitted
        self._summary = MappingProxyType({})

    def capture_rest_bounds(self, frame, preset=None, *, replace=False):
        preset = self.preset if preset is None else preset
        if preset not in ("with-wings", "without-wings") or type(replace) is not bool:
            raise NativeFramingError("Rest bounds require an explicit wing preset.")
        key = (preset, self.body_mode)
        if key in self._rest_bounds and not replace:
            return self._rest_bounds[key]
        bounds = visible_bounds(frame, fallback=EMPTY_REST_BOUNDS, rounded=True)
        if key not in self._rest_bounds or replace:
            self._rest_bounds[key] = bounds
        if self._speech_bounds is None:
            self._speech_bounds = _bounds(bounds)
        return self._rest_bounds[key]

    def capture_speech_bounds(self, frame):
        bounds = visible_bounds(frame, fallback=self.speech_bounds)
        self._speech_bounds = _bounds(bounds)
        return self._speech_bounds

    def _bounds_for_current(self):
        return self._rest_bounds.get((self.preset, self.body_mode),
            self._rest_bounds.get(("with-wings", self.body_mode), DEFAULT_BOUNDS))

    def matrix(self, frame, width, height, *, body_pose=None, lean_strength=1):
        if any(type(value) is not int or not 1 <= value <= 8192 for value in (width, height)):
            raise NativeFramingError("The framebuffer requires bounded positive dimensions.")
        lean_strength = _number(lean_strength, "Body lean strength", minimum=0, maximum=1)
        if body_pose is None:
            authored = getattr(frame, "authored_pose", None)
            body_pose = getattr(authored, "render_body", {})
        if not isinstance(body_pose, Mapping):
            raise NativeFramingError("Body lean requires an authored pose mapping.")
        pose = {name: _number(body_pose.get(name, 0), "Body pose")
            for name in ("bodyX", "bodyY", "bodyZ")}
        # A repaint may precede evaluation of newly selected wings or parts.
        # Only the owner can admit a frame for the current rest preset.
        bounds = self._bounds_for_current()
        margin = self.config["motionMargin"]
        lean = {"x": 0., "y": 0.} if self.capabilities["hasBodyRig"] else body_lean_margin(bounds)
        fit = {"minX": bounds["minX"] - margin["left"] - lean["x"],
            "maxX": bounds["maxX"] + margin["right"] + lean["x"],
            "minY": bounds["minY"] - margin["bottom"] - lean["y"],
            "maxY": bounds["maxY"] + margin["top"] + lean["y"]}
        extent_x, extent_y = max(.01, fit["maxX"] - fit["minX"]), max(.01, fit["maxY"] - fit["minY"])
        center_x, center_y = (fit["minX"] + fit["maxX"]) * .5, (fit["minY"] + fit["maxY"]) * .5
        aspect = width / height
        usable = 2 * max(.1, 1 - 2 * self.config["padding"])
        scale_y = min(usable / extent_y, usable / extent_x * aspect) * self.config["scaleMultiplier"]
        scale_x = scale_y / aspect
        translate_x = -scale_x * center_x + self.config["offsetX"]
        translate_y = -scale_y * center_y + self.config["offsetY"]
        projection = tuple(_float32(value) for value in (scale_x, 0, 0, 0, 0, scale_y,
            0, 0, 0, 0, 1, 0, translate_x, translate_y, 0, 1))
        if not self.capabilities["hasBodyRig"]:
            projection = multiply_matrices(projection, body_lean_transform(bounds, pose, lean_strength))
        self._summary = MappingProxyType({"preset": self.preset, "show_wings": self.show_wings,
            "body_mode": self.body_mode, "has_body_rig": self.capabilities["hasBodyRig"],
            "wing_parameter_available": self.capabilities["wingParameterId"] is not None,
            "hidden_part_count": len(self.part_overrides), "rest_bounds": _bounds(bounds),
            "fit_bounds": MappingProxyType(fit), "canvas_aspect": aspect,
            "padding": self.config["padding"], "scale_x": scale_x, "scale_y": scale_y,
            "translate_x": translate_x, "translate_y": translate_y})
        return projection

    def report(self):
        """Return fresh JSON-compatible diagnostics without model vertices."""
        return {key: dict(value) if isinstance(value, Mapping) else value
            for key, value in self._summary.items()}
