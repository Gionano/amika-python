"""Bounded Qt monitor observations and pure logical/pixel geometry checks."""

from dataclasses import dataclass
import math
import weakref

from PySide6.QtCore import QObject, QThread, QTimer, Qt, Signal, Slot
from PySide6.QtGui import QGuiApplication


MAX_MONITORS = 64
MAX_COORDINATE = 100000
MAX_EXTENT = 32768
MIN_AVATAR_EXTENT = 64
MAX_AVATAR_EXTENT = 2048


class DisplayError(ValueError):
    """Display admission or Qt-thread ownership was not established."""


def _rectangle(value, *, avatar=False):
    if (not isinstance(value, (tuple, list)) or len(value) != 4
            or any(type(item) is not int for item in value)
            or any(abs(item) > MAX_COORDINATE for item in value[:2])):
        raise DisplayError("invalid_display_geometry")
    low, high = (MIN_AVATAR_EXTENT, MAX_AVATAR_EXTENT) if avatar else (1, MAX_EXTENT)
    if any(not low <= item <= high for item in value[2:]):
        raise DisplayError("invalid_display_geometry")
    return tuple(value)


def _scale(value):
    if type(value) not in (int, float) or not math.isfinite(value) or not 0.5 <= value <= 8:
        raise DisplayError("invalid_display_scale")
    return float(value)


def _dpi(value):
    if (not isinstance(value, (tuple, list)) or len(value) != 2
            or any(type(item) not in (int, float) or not math.isfinite(item)
                   or not 1 <= item <= 1000 for item in value)):
        raise DisplayError("invalid_display_dpi")
    return tuple(float(item) for item in value)


@dataclass(frozen=True, slots=True)
class ScreenSnapshot:
    """Anonymous monitor metadata; no serial number, manufacturer, or name."""

    index: int
    geometry: tuple[int, int, int, int]
    available_geometry: tuple[int, int, int, int]
    device_pixel_ratio: float
    logical_dpi: tuple[float, float]
    physical_dpi: tuple[float, float]

    def __post_init__(self):
        if type(self.index) is not int or not 0 <= self.index < MAX_MONITORS:
            raise DisplayError("invalid_display_index")
        object.__setattr__(self, "geometry", _rectangle(self.geometry))
        object.__setattr__(self, "available_geometry", _rectangle(self.available_geometry))
        x, y, width, height = self.geometry
        ax, ay, awidth, aheight = self.available_geometry
        if ax < x or ay < y or ax + awidth > x + width or ay + aheight > y + height:
            raise DisplayError("available_geometry_outside_screen")
        object.__setattr__(self, "device_pixel_ratio", _scale(self.device_pixel_ratio))
        object.__setattr__(self, "logical_dpi", _dpi(self.logical_dpi))
        object.__setattr__(self, "physical_dpi", _dpi(self.physical_dpi))

    def report(self):
        return {"index": self.index, "geometry": list(self.geometry),
                "available_geometry": list(self.available_geometry),
                "device_pixel_ratio": self.device_pixel_ratio,
                "logical_dpi": list(self.logical_dpi), "physical_dpi": list(self.physical_dpi)}


def plan_placement(geometry, available_geometry):
    """Keep logical size and clamp position inside one selected available screen.

    Negative virtual-desktop coordinates are valid. Refuse a screen too small
    for the requested avatar rather than silently resize or span monitors.
    """
    x, y, width, height = _rectangle(geometry, avatar=True)
    left, top, available_width, available_height = _rectangle(available_geometry)
    if width > available_width or height > available_height:
        raise DisplayError("avatar_does_not_fit_screen")
    x = min(max(x, left), left + available_width - width)
    y = min(max(y, top), top + available_height - height)
    return _rectangle((x, y, width, height), avatar=True)


def framebuffer_evidence(logical_size, device_pixel_ratio, physical_size):
    """Compare a rendered framebuffer with logical size and Qt's reported scale.

    One physical pixel per dimension admits Qt rounding at fractional scales.
    This comparison alone never establishes cross-monitor DPI acceptance.
    """
    def size(value):
        if (not isinstance(value, (list, tuple)) or len(value) != 2
                or any(type(item) is not int or not 1 <= item <= MAX_EXTENT for item in value)):
            raise DisplayError("invalid_framebuffer_size")
        return tuple(value)

    logical, physical = size(logical_size), size(physical_size)
    ratio = _scale(device_pixel_ratio)
    expected = tuple(math.floor(item * ratio + 0.5) for item in logical)
    if any(item > MAX_EXTENT for item in expected):
        raise DisplayError("framebuffer_size_limit")
    return {"logical_size": list(logical), "device_pixel_ratio": ratio,
            "expected_physical_size": list(expected), "observed_physical_size": list(physical),
            "rounding_tolerance_pixels": 1,
            "dimensions_match": all(abs(a - b) <= 1 for a, b in zip(expected, physical)),
            "mixed_dpi_verified": False}


def _application(app):
    app = app or QGuiApplication.instance()
    if app is None:
        raise DisplayError("qt_application_required")
    try:
        if QThread.currentThread() != app.thread():
            raise DisplayError("qt_gui_thread_required")
    except (AttributeError, RuntimeError):
        raise DisplayError("qt_application_unavailable") from None
    return app


def _qt_rectangle(rect):
    return _rectangle((rect.x(), rect.y(), rect.width(), rect.height()))


def _screens(app):
    try:
        screens = app.screens()
        if len(screens) > MAX_MONITORS:
            raise DisplayError("display_count_limit")
        return tuple(screens)
    except (AttributeError, RuntimeError, TypeError):
        raise DisplayError("display_unavailable") from None


def screen_inventory(app=None):
    """Read QScreen metadata on the owning GUI thread, without changing Windows."""
    app = _application(app)
    result = []
    try:
        for index, screen in enumerate(_screens(app)):
            result.append(ScreenSnapshot(
                index, _qt_rectangle(screen.geometry()), _qt_rectangle(screen.availableGeometry()),
                screen.devicePixelRatio(),
                (screen.logicalDotsPerInchX(), screen.logicalDotsPerInchY()),
                (screen.physicalDotsPerInchX(), screen.physicalDotsPerInchY())))
    except (AttributeError, RuntimeError, TypeError):
        raise DisplayError("display_unavailable") from None
    return tuple(result)


def inventory_report(snapshots, *, observed=False):
    """Label simulated inventories explicitly; monitor count does not accept DPI."""
    if (not isinstance(snapshots, (tuple, list)) or len(snapshots) > MAX_MONITORS
            or any(type(item) is not ScreenSnapshot for item in snapshots)
            or type(observed) is not bool
            or len({item.index for item in snapshots}) != len(snapshots)):
        raise DisplayError("invalid_display_inventory")
    scales = {item.device_pixel_ratio for item in snapshots}
    return {"source": "qt_native_observation" if observed else "deterministic_fixture",
            "monitor_count": len(snapshots), "distinct_scale_count": len(scales),
            "distinct_dpr_monitor_count": len(scales),
            "mixed_scale_detected": len(scales) > 1, "mixed_dpi_verified": False,
            "monitors": [item.report() for item in snapshots]}


class ScreenEvents(QObject):
    """Retain screen subscriptions; queue, coalesce, and fence observations."""

    changed = Signal(object)
    failed = Signal(str)
    _requested = Signal()

    def __init__(self, app=None):
        app = _application(app)
        super().__init__(app)
        self._app = app
        self._closed = False
        self._connections = []
        self._screen_connections = []
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._refresh)
        self._requested.connect(self._schedule, Qt.ConnectionType.QueuedConnection)
        self.snapshots = screen_inventory(app)
        self.revision = 0
        owner = weakref.ref(self)

        def hint(*_):
            value = owner()
            if value is not None and not value._closed:
                value._requested.emit()

        self._hint = hint
        try:
            for name in ("screenAdded", "screenRemoved"):
                signal = getattr(app, name)
                signal.connect(hint)
                self._connections.append((signal, hint))
            app.aboutToQuit.connect(self.close)
            self._connections.append((app.aboutToQuit, self.close))
            self._subscribe_screens()
        except (AttributeError, RuntimeError):
            self.close()
            raise DisplayError("display_events_unavailable") from None

    def report(self):
        return {**inventory_report(self.snapshots, observed=True), "revision": self.revision,
                "closed": self._closed}

    @staticmethod
    def _disconnect(connections):
        for signal, callback in connections:
            try:
                signal.disconnect(callback)
            except (RuntimeError, TypeError):
                pass  # A removed QScreen may already have been deleted by Qt.
        connections.clear()

    def _subscribe_screens(self):
        self._disconnect(self._screen_connections)
        for screen in _screens(self._app):
            for name in ("geometryChanged", "availableGeometryChanged",
                         "logicalDotsPerInchChanged", "physicalDotsPerInchChanged"):
                signal = getattr(screen, name)
                signal.connect(self._hint)
                self._screen_connections.append((signal, self._hint))

    @Slot()
    def _schedule(self):
        if not self._closed and not self._timer.isActive():
            self._timer.start(0)

    @Slot()
    def _refresh(self):
        if self._closed:
            return
        try:
            snapshots = screen_inventory(self._app)
            self._subscribe_screens()
        except (DisplayError, AttributeError, RuntimeError):
            self.failed.emit("display_unavailable")
            return
        if snapshots != self.snapshots:
            self.snapshots = snapshots
            self.revision += 1
            self.changed.emit(self.report())

    @Slot()
    def close(self):
        _application(self._app)
        if self._closed:
            return
        self._closed = True
        self._timer.stop()
        self._disconnect(self._screen_connections)
        self._disconnect(self._connections)
