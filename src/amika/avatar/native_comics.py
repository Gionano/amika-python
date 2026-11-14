"""Explicit passive SVG assets and native comic overlays above copied frames.

SVG admission is pure Python. Qt objects are created only by the renderer owner;
painting reuses a prepared frame and never advances the animation timeline.
"""

from collections.abc import Mapping
from dataclasses import dataclass, field
import hashlib
import math
import re
from threading import current_thread
from types import MappingProxyType
import xml.etree.ElementTree as ET

from .emotion_banks import ComicTimeline, _options


MAX_SVG_BYTES = 256 * 1024
MAX_SVG_ELEMENTS = 512
MAX_SVG_DEPTH = 16
MAX_SVG_NUMBERS = 32768
MAX_SYMBOLS = 32
MAX_TOTAL_SVG_BYTES = 4 * 1024 * 1024
SVG_NAMESPACE = "http://www.w3.org/2000/svg"
_NUMBER_PATTERN = r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?"
_NUMBER = re.compile(_NUMBER_PATTERN)
_PATH_TOKEN = re.compile(r"[MmZzLlHhVvCcSsQqTtAa]|" + _NUMBER_PATTERN)
_PATH_ARITY = {"m": 2, "z": 0, "l": 2, "h": 1, "v": 1,
               "c": 6, "s": 4, "q": 4, "t": 2, "a": 7}
_GEOMETRY = {"svg": {"width", "height", "viewBox", "version", "preserveAspectRatio"},
    "g": set(), "title": set(), "desc": set(), "path": {"d"},
    "rect": {"x", "y", "width", "height", "rx", "ry"},
    "circle": {"cx", "cy", "r"}, "ellipse": {"cx", "cy", "rx", "ry"},
    "line": {"x1", "y1", "x2", "y2"}, "polyline": {"points"}, "polygon": {"points"}}
_COMMON = {"fill", "stroke", "stroke-width", "stroke-linecap", "stroke-linejoin",
           "stroke-miterlimit", "fill-rule", "opacity", "fill-opacity", "stroke-opacity",
           "transform", "id"}
_COLORS = {"none", "currentColor", "transparent", "black", "white", "red", "green",
           "blue", "yellow", "gray", "grey", "magenta", "cyan"}


class SvgValidationError(ValueError):
    """An explicitly selected SVG exceeds the supported passive profile."""


class NativeComicError(ValueError):
    """Comic ownership, layout or native rendering cannot proceed safely."""


def _finite(value, *, error=NativeComicError, limit=1e9):
    if type(value) not in (int, float):
        raise error("Finite numeric values are required.")
    try:
        value = float(value)
    except OverflowError:
        raise error("Numeric values exceed their limit.") from None
    if not math.isfinite(value) or abs(value) > limit:
        raise error("Numeric values exceed their limit.")
    return value


def _svg_numbers(value, *, maximum=8192):
    if type(value) is not str or len(value) > 65536:
        raise SvgValidationError("SVG numeric data exceeds its limit.")
    tokens = _NUMBER.findall(value)
    if (not tokens or len(tokens) > maximum
            or _NUMBER.sub("", value).strip(" ,\t\r\n")):
        raise SvgValidationError("SVG numeric data is malformed.")
    result = tuple(_finite(float(token), error=SvgValidationError, limit=1e6)
                   for token in tokens)
    return result


def _path_numbers(value):
    if type(value) is not str or not value or len(value) > 65536:
        raise SvgValidationError("SVG paths require bounded command data.")
    tokens = _PATH_TOKEN.findall(value)
    if (not tokens or tokens[0] not in ("m", "M") or len(tokens) > 16384
            or _PATH_TOKEN.sub("", value).strip(" ,\t\r\n")):
        raise SvgValidationError("SVG paths contain unsupported command data.")
    count, index = 0, 0
    while index < len(tokens):
        command = tokens[index]
        if command.lower() not in _PATH_ARITY or len(command) != 1:
            raise SvgValidationError("SVG paths require ordered commands.")
        arity, index = _PATH_ARITY[command.lower()], index + 1
        numbers = []
        while index < len(tokens) and not (len(tokens[index]) == 1
                and tokens[index].lower() in _PATH_ARITY):
            numbers.append(_finite(float(tokens[index]), error=SvgValidationError, limit=1e6))
            index += 1
        if arity == 0:
            if numbers:
                raise SvgValidationError("Closed SVG paths cannot contain trailing coordinates.")
        elif not numbers or len(numbers) % arity:
            raise SvgValidationError("SVG path coordinates do not match their command.")
        if command.lower() == "a":
            for offset in range(0, len(numbers), 7):
                if (min(numbers[offset:offset + 2]) < 0
                        or numbers[offset + 3] not in (0, 1)
                        or numbers[offset + 4] not in (0, 1)):
                    raise SvgValidationError("SVG arc radii and flags are invalid.")
        count += len(numbers)
        if count > 8192:
            raise SvgValidationError("SVG path work exceeds its limit.")
    return count


def _transform_numbers(value):
    if len(value) > 4096:
        raise SvgValidationError("SVG transforms exceed their limit.")
    pattern = re.compile(r"(matrix|translate|scale|rotate|skewX|skewY)\s*\(([^()]*)\)")
    matches = list(pattern.finditer(value))
    if (not matches or len(matches) > 32
            or pattern.sub("", value).strip(" ,\t\r\n")):
        raise SvgValidationError("SVG transforms contain unsupported operations.")
    count = 0
    arities = {"matrix": (6,), "translate": (1, 2), "scale": (1, 2),
               "rotate": (1, 3), "skewX": (1,), "skewY": (1,)}
    for match in matches:
        numbers = _svg_numbers(match.group(2), maximum=6)
        if len(numbers) not in arities[match.group(1)]:
            raise SvgValidationError("SVG transform argument count is invalid.")
        count += len(numbers)
    return count


def _attribute(name, value, tag):
    if name not in _COMMON | _GEOMETRY[tag] or len(value) > 65536:
        raise SvgValidationError("SVG attributes exceed the passive profile.")
    if name in ("fill", "stroke"):
        if value not in _COLORS and re.fullmatch(r"#[0-9a-fA-F]{3,4}|#[0-9a-fA-F]{6}|#[0-9a-fA-F]{8}", value) is None:
            raise SvgValidationError("SVG paint requires a supported solid color.")
        return 0
    enums = {"stroke-linecap": ("butt", "round", "square"),
        "stroke-linejoin": ("miter", "round", "bevel"), "fill-rule": ("nonzero", "evenodd"),
        "version": ("1.0", "1.1", "2.0")}
    if name in enums:
        if value not in enums[name]:
            raise SvgValidationError("SVG attributes contain unsupported values.")
        return 0
    if name == "preserveAspectRatio":
        if re.fullmatch(r"none|x(?:Min|Mid|Max)Y(?:Min|Mid|Max)(?:\s+(?:meet|slice))?", value) is None:
            raise SvgValidationError("SVG aspect ratio is unsupported.")
        return 0
    if name == "id":
        if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.:-]{0,127}", value) is None:
            raise SvgValidationError("SVG IDs require bounded plain identifiers.")
        return 0
    if name == "d":
        return _path_numbers(value)
    if name == "transform":
        return _transform_numbers(value)
    if name in ("width", "height") and value.endswith("px"):
        value = value[:-2]
    numbers = _svg_numbers(value)
    if name == "viewBox":
        if len(numbers) != 4 or min(numbers[2:]) <= 0 or max(numbers[2:]) > 4096:
            raise SvgValidationError("SVG viewBox dimensions exceed their limit.")
    elif name == "points":
        if len(numbers) < 4 or len(numbers) % 2:
            raise SvgValidationError("SVG point pairs are malformed.")
    elif len(numbers) != 1:
        raise SvgValidationError("SVG scalar attributes require one number.")
    elif name in ("opacity", "fill-opacity", "stroke-opacity") and not 0 <= numbers[0] <= 1:
        raise SvgValidationError("SVG opacity must be between zero and one.")
    elif name in ("width", "height", "r", "rx", "ry", "stroke-width", "stroke-miterlimit") and numbers[0] < 0:
        raise SvgValidationError("SVG dimensions and strokes cannot be negative.")
    return len(numbers)


@dataclass(frozen=True)
class SvgDocument:
    data: bytes = field(repr=False)
    width: float
    height: float
    view_box: tuple
    sha256: str


def validate_svg(data):
    """Admit bounded, static geometry before any Qt/native XML parsing.

    Resource references, XML declarations other than UTF-8 1.0, scripts, events,
    styles, filters, animation, and unsupported namespaces/elements all reject.
    Original source bytes remain unchanged and immutable.
    """
    if type(data) is not bytes or not 1 <= len(data) <= MAX_SVG_BYTES:
        raise SvgValidationError("SVG sources must be bounded immutable bytes.")
    try:
        text = data.decode("utf-8-sig")
    except UnicodeError:
        raise SvgValidationError("SVG sources require UTF-8.") from None
    if "<!" in text or "\0" in text:
        raise SvgValidationError("SVG XML resource declarations are unsupported.")
    if "<?" in text:
        declaration = re.match(r"^\s*<\?xml\s+version=[\"']1\.0[\"']"
            r"(?:\s+encoding=[\"']UTF-8[\"'])?(?:\s+standalone=[\"'](?:yes|no)[\"'])?\s*\?>", text)
        if declaration is None or "<?" in text[declaration.end():]:
            raise SvgValidationError("SVG processing instructions are unsupported.")
    try:
        root = ET.fromstring(text)
    except (ET.ParseError, ValueError, RecursionError):
        raise SvgValidationError("SVG XML is malformed.") from None
    count = number_count = 0
    stack = [(root, 1)]
    while stack:
        element, depth = stack.pop()
        count += 1
        if count > MAX_SVG_ELEMENTS or depth > MAX_SVG_DEPTH:
            raise SvgValidationError("SVG tree work exceeds its limit.")
        tag = element.tag
        if tag.startswith("{"):
            if not tag.startswith("{" + SVG_NAMESPACE + "}"):
                raise SvgValidationError("SVG namespaces are unsupported.")
            tag = tag[len(SVG_NAMESPACE) + 2:]
        if tag not in _GEOMETRY or element is root and tag != "svg":
            raise SvgValidationError("SVG elements exceed the passive profile.")
        if element is not root and tag == "svg":
            raise SvgValidationError("Nested SVG viewports are unsupported.")
        if len(element.attrib) > 32:
            raise SvgValidationError("SVG attribute counts exceed their limit.")
        if tag not in ("title", "desc") and element.text and element.text.strip():
            raise SvgValidationError("Only SVG title/description text is supported.")
        if element.tail and element.tail.strip():
            raise SvgValidationError("SVG mixed text is unsupported.")
        for name, value in element.attrib.items():
            number_count += _attribute(name, value, tag)
            if number_count > MAX_SVG_NUMBERS:
                raise SvgValidationError("SVG numeric work exceeds its limit.")
        stack.extend((child, depth + 1) for child in element)
    dimensions = []
    for name in ("width", "height"):
        value = root.attrib.get(name)
        if value is None:
            raise SvgValidationError("SVG width and height must be explicit.")
        value = value[:-2] if value.endswith("px") else value
        dimension = _svg_numbers(value, maximum=1)[0]
        if not 0 < dimension <= 4096:
            raise SvgValidationError("SVG root dimensions exceed their limit.")
        dimensions.append(dimension)
    view_box = _svg_numbers(root.attrib.get("viewBox", f"0 0 {dimensions[0]} {dimensions[1]}"), maximum=4)
    intrinsic_scale, view_scale = max(dimensions), max(view_box[2:])
    same_aspect = all(math.isclose(dimensions[index] / intrinsic_scale,
        view_box[index + 2] / view_scale, rel_tol=1e-12, abs_tol=0) for index in (0, 1))
    if not same_aspect and root.attrib.get("preserveAspectRatio") != "none":
        raise SvgValidationError("Differing SVG viewport ratios require preserveAspectRatio='none'.")
    return SvgDocument(data, *dimensions, view_box, hashlib.sha256(data).hexdigest())


def project_head_anchor(matrix, bounds, values, viewport, scale=1):
    """Project the reference head anchor and clamp it within logical pixels."""
    if not isinstance(matrix, (tuple, list)) or len(matrix) != 16:
        raise NativeComicError("A complete projection matrix is required.")
    matrix = tuple(_finite(value) for value in matrix)
    if not isinstance(bounds, Mapping) or not isinstance(values, Mapping):
        raise NativeComicError("Copied bounds and parameter values are required.")
    try:
        lo_x, hi_x, lo_y, hi_y = (_finite(bounds[key]) for key in ("minX", "maxX", "minY", "maxY"))
    except KeyError:
        raise NativeComicError("Complete model-local bounds are required.") from None
    if lo_x >= hi_x or lo_y >= hi_y:
        raise NativeComicError("Model-local bounds require positive dimensions.")
    if not isinstance(viewport, (tuple, list)) or len(viewport) not in (2, 4):
        raise NativeComicError("A logical-pixel viewport is required.")
    rect = tuple(_finite(value) for value in viewport)
    left, top, width, height = (0., 0., *rect) if len(rect) == 2 else rect
    if not 20 <= width <= 8192 or not 20 <= height <= 8192:
        raise NativeComicError("Viewport dimensions exceed their limits.")
    scale = _finite(scale)
    if not 0 <= scale <= 100:
        raise NativeComicError("Comic scale exceeds its limit.")
    angle_x, angle_y, body_x = (_finite(values.get(name, 0)) for name in (
        "ParamAngleX", "ParamAngleY", "ParamBodyAngleX"))
    x = (lo_x + hi_x) / 2 + .12 + angle_x * .002 + body_x * .001
    y = hi_y - (hi_y - lo_y) * .21 + .08 + angle_y * .001
    ndc_x, ndc_y = matrix[0] * x + matrix[4] * y + matrix[12], matrix[1] * x + matrix[5] * y + matrix[13]
    size = max(20., min(min(140., width, height), abs(matrix[5]) * height * .04 * scale))
    anchor_x = left + max(size / 2, min(width - size / 2, (ndc_x + 1) * width / 2))
    anchor_y = top + max(size / 2, min(height - size / 2, (1 - ndc_y) * height / 2))
    return anchor_x, anchor_y, size


@dataclass(frozen=True)
class ComicFrame:
    symbol: str | None
    alpha: float
    x: float
    y: float
    size: float
    _owner: object = field(repr=False, compare=False)
    _anchor_scale: float = field(default=1., repr=False, compare=False)

    @property
    def rect(self):
        return self.x - self.size / 2, self.y - self.size / 2, self.size, self.size


class NativeComics:
    """One renderer-owned set of passive SVGs and prepared native paint frames."""

    def __init__(self, effects, svg_sources, get_options=lambda: {}, *, renderer_factory=None):
        if isinstance(effects, Mapping) and "effects" in effects:
            effects = effects["effects"]
        if (not isinstance(effects, Mapping) or not isinstance(svg_sources, Mapping)
                or len(effects) > MAX_SYMBOLS or set(effects) != set(svg_sources)
                or not callable(get_options)
                or renderer_factory is not None and not callable(renderer_factory)):
            raise NativeComicError("Explicit bounded comic assets and options are required.")
        documents, admitted, total = {}, {}, 0
        for name, effect in effects.items():
            if (type(name) is not str or re.fullmatch(r"[A-Za-z0-9_-]{1,64}", name) is None
                    or not isinstance(effect, Mapping)):
                raise NativeComicError("Comic effect identities are invalid.")
            size = _finite(effect.get("sizeScale", 1))
            if not 0 <= size <= 10:
                raise NativeComicError("Comic effect size exceeds its limit.")
            document = validate_svg(svg_sources[name])
            total += len(document.data)
            if total > MAX_TOTAL_SVG_BYTES:
                raise NativeComicError("Comic asset bytes exceed their aggregate limit.")
            documents[name], admitted[name] = document, MappingProxyType({"sizeScale": size})
        self.documents, self.effects = MappingProxyType(documents), MappingProxyType(admitted)
        self.get_options, self._renderer_factory = get_options, renderer_factory
        self._owner_thread, self._owner = current_thread(), object()
        self._renderers, self._frame = {}, None
        self._disposed = False
        self._options_snapshot = {}
        self.timeline = ComicTimeline(lambda: self._options_snapshot)
        self._visible_symbol, self._last_time = None, None

    def _ensure(self):
        if self._disposed or current_thread() is not self._owner_thread:
            raise NativeComicError("Comic renderer is disposed or owned by another thread.")

    def _clock(self, time):
        time = _finite(time)
        if time < 0 or self._last_time is not None and time < self._last_time:
            raise NativeComicError("Comic clocks must be nonnegative and monotonic.")
        return time

    def trigger(self, cue, time):
        self._ensure()
        time = self._clock(time)
        self._options_snapshot = _options(self.get_options)
        accepted = self.timeline.trigger(cue, time)
        if accepted:
            symbol = self.timeline.current["symbol"]
            if symbol not in self.documents:
                self.timeline.clear()
                accepted = False
            else:
                self._visible_symbol = symbol
        self._last_time = time
        return accepted

    def clear(self):
        self._ensure()
        self.timeline.clear()

    def reset(self):
        self._ensure()
        self.timeline.reset()
        self._visible_symbol = self._last_time = self._frame = None

    def prepare_frame(self, time, delta, projection, speech_bounds, viewport, values=None):
        self._ensure()
        time, delta = self._clock(time), _finite(delta)
        if not 0 <= delta <= .25:
            raise NativeComicError("Comic frame delta exceeds its limit.")
        options = _options(self.get_options)
        current = self.timeline.current
        if options["comicEnabled"] == "off" or current is not None and time >= current["end"]:
            current = None
        symbol = current["symbol"] if current is not None else self._visible_symbol
        effect = self.effects.get(current["symbol"], {}) if current is not None else {}
        scale = options["symbolSize"] * effect.get("sizeScale", 1)
        anchor = project_head_anchor(projection, speech_bounds, {} if values is None else values,
            viewport, scale)
        self._options_snapshot = options
        state = self.timeline.update(time, delta)
        if state["current"] is not None:
            self._visible_symbol = state["current"]["symbol"]
        elif state["alpha"] <= 0:
            symbol = None
            self._visible_symbol = None
        frame = ComicFrame(symbol, state["alpha"], *anchor, self._owner, scale)
        self._last_time, self._frame = time, frame
        return frame

    def reproject_frame(self, projection, speech_bounds, viewport, values=None, *, frame=None):
        """Reposition the current prepared frame without advancing clocks or options."""
        self._ensure()
        frame = self._frame if frame is None else frame
        if (type(frame) is not ComicFrame or frame is not self._frame
                or frame._owner is not self._owner):
            raise NativeComicError("Reproject only this renderer's current prepared comic frame.")
        anchor = project_head_anchor(projection, speech_bounds, {} if values is None else values,
            viewport, frame._anchor_scale)
        return ComicFrame(frame.symbol, frame.alpha, *anchor, self._owner, frame._anchor_scale)

    def prepare_renderers(self):
        self._ensure()
        if len(self._renderers) == len(self.documents):
            return
        factory = self._renderer_factory
        if factory is None:
            from PySide6.QtCore import QByteArray, QCoreApplication, QThread
            from PySide6.QtSvg import QSvgRenderer
            app = QCoreApplication.instance()
            if app is None or QThread.currentThread() != app.thread():
                raise NativeComicError("Native SVG parsing requires the Qt application owner.")
            def factory(data):
                return QSvgRenderer(QByteArray(data))
        renderers = {}
        try:
            for name, document in self.documents.items():
                renderer = factory(document.data)
                if not renderer.isValid():
                    raise NativeComicError("Qt rejected an admitted passive SVG.")
                renderers[name] = renderer
        except Exception:
            renderers.clear()
            raise
        self._renderers = renderers

    def paint(self, painter, frame=None):
        self._ensure()
        frame = self._frame if frame is None else frame
        if frame is None:
            return False
        if type(frame) is not ComicFrame or frame._owner is not self._owner:
            raise NativeComicError("Paint only this renderer's prepared comic frames.")
        if frame.symbol is None or frame.alpha <= 0:
            return False
        if hasattr(painter, "isActive") and not painter.isActive():
            raise NativeComicError("Native comic painting requires an active painter.")
        self.prepare_renderers()
        from PySide6.QtCore import QRectF
        document = self.documents[frame.symbol]
        longest = max(document.width, document.height)
        width, height = (frame.size * dimension / longest
                         for dimension in (document.width, document.height))
        target = QRectF(frame.x - width / 2, frame.y - height / 2, width, height)
        painter.save()
        try:
            painter.setOpacity(frame.alpha)
            self._renderers[frame.symbol].render(painter, target)
        finally:
            painter.restore()
        return True

    def close(self):
        if current_thread() is not self._owner_thread:
            raise NativeComicError("Dispose comic assets on their owning thread.")
        if self._disposed:
            return True
        self.timeline.reset()
        self._renderers.clear()
        self.documents = self.effects = MappingProxyType({})
        self._visible_symbol = self._frame = None
        self._options_snapshot = {}
        self._disposed = True
        return True

    dispose = close
