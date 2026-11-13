"""Deterministic monitor/scale fixtures; no host display setting is changed."""

from dataclasses import FrozenInstanceError
import threading

import pytest
from PySide6.QtCore import QObject, QRect, Signal
from PySide6.QtWidgets import QApplication

from amika.desktop.display import (
    DisplayError, ScreenEvents, ScreenSnapshot, framebuffer_evidence, inventory_report,
    plan_placement, screen_inventory,
)


def snapshot(index=0, geometry=(0, 0, 1920, 1080), ratio=1.0):
    return ScreenSnapshot(index, geometry, geometry, ratio, (96, 96), (96, 96))


@pytest.mark.parametrize("geometry,available,expected", [
    ((750, 206, 420, 620), (0, 0, 1920, 1040), (750, 206, 420, 620)),
    ((750, 206, 420, 620), (-1920, -100, 1920, 1040), (-420, 206, 420, 620)),
    ((-5000, -1000, 420, 620), (-1920, -1080, 1920, 1040), (-1920, -1000, 420, 620)),
    ((2000, 1000, 420, 620), (1920, 0, 1280, 680), (2000, 60, 420, 620)),
    ((0, 0, 420, 620), (-420, -620, 420, 620), (-420, -620, 420, 620)),
])
def test_placement_preserves_logical_size_and_available_monitor_bounds(
        geometry, available, expected):
    placed = plan_placement(geometry, available)
    assert placed == expected and placed[2:] == geometry[2:]
    assert available[0] <= placed[0] <= available[0] + available[2] - placed[2]
    assert available[1] <= placed[1] <= available[1] + available[3] - placed[3]


@pytest.mark.parametrize("available", [(0, 0, 419, 1000), (0, 0, 1000, 619)])
def test_too_small_screen_does_not_silently_resize_avatar(available):
    with pytest.raises(DisplayError, match="avatar_does_not_fit_screen"):
        plan_placement((100, 100, 420, 620), available)


@pytest.mark.parametrize("geometry", [
    None, (0, 0, 420), (True, 0, 420, 620), (0, 0, 420.0, 620),
    (100001, 0, 420, 620), (0, -100001, 420, 620),
    (0, 0, 63, 620), (0, 0, 420, 2049),
])
def test_invalid_or_unbounded_avatar_geometry_is_rejected(geometry):
    with pytest.raises(DisplayError):
        plan_placement(geometry, (0, 0, 1920, 1040))


@pytest.mark.parametrize("ratio,physical,expected", [
    (1, (420, 620), (420, 620)),
    (1.25, (525, 775), (525, 775)),
    (1.5, (630, 930), (630, 930)),
    (2, (840, 1240), (840, 1240)),
])
def test_native_pixel_size_tracks_logical_size_without_resizing(ratio, physical, expected):
    evidence = framebuffer_evidence((420, 620), ratio, physical)
    assert evidence["expected_physical_size"] == list(expected)
    assert evidence["dimensions_match"]
    assert evidence["mixed_dpi_verified"] is False


def test_fractional_qt_rounding_accepts_only_one_physical_pixel_per_dimension():
    near = framebuffer_evidence((421, 621), 1.25, (527, 777))
    assert near["expected_physical_size"] == [526, 776] and near["dimensions_match"]
    assert not framebuffer_evidence((421, 621), 1.25, (528, 777))["dimensions_match"]
    assert not framebuffer_evidence((420, 620), 1.5, (420, 620))["dimensions_match"]


@pytest.mark.parametrize("ratio", [True, None, "1.5", float("nan"), float("inf"), 0.49, 8.01])
def test_invalid_monitor_scale_is_rejected(ratio):
    with pytest.raises(DisplayError, match="invalid_display_scale"):
        framebuffer_evidence((420, 620), ratio, (420, 620))


@pytest.mark.parametrize("size", [None, (0, 620), (420, -1), (True, 620), (420.0, 620),
                                  (32769, 620), (420, 620, 4)])
def test_invalid_framebuffer_dimensions_do_not_become_evidence(size):
    with pytest.raises(DisplayError):
        framebuffer_evidence((420, 620), 1, size)


def test_scaled_framebuffer_limit_is_admitted_before_reporting_match():
    with pytest.raises(DisplayError, match="framebuffer_size_limit"):
        framebuffer_evidence((32768, 100), 2, (32768, 200))


def test_snapshot_is_immutable_and_reports_only_anonymous_geometry_metadata():
    value = snapshot(geometry=(-1920, 0, 1920, 1080), ratio=1.5)
    with pytest.raises(FrozenInstanceError):
        value.index = 2
    report = value.report()
    report["geometry"][0] = 10
    assert value.geometry[0] == -1920
    assert set(report) == {"index", "geometry", "available_geometry", "device_pixel_ratio",
                           "logical_dpi", "physical_dpi"}


@pytest.mark.parametrize("index", [True, -1, 64, "0"])
def test_snapshot_index_is_bounded(index):
    with pytest.raises(DisplayError, match="invalid_display_index"):
        snapshot(index)


@pytest.mark.parametrize("dpi", [(0, 96), (96, float("nan")), (True, 96), (96,), (1001, 96)])
def test_invalid_qt_dpi_never_enters_a_monitor_snapshot(dpi):
    with pytest.raises(DisplayError, match="invalid_display_dpi"):
        ScreenSnapshot(0, (0, 0, 1920, 1080), (0, 0, 1920, 1040), 1, dpi, (96, 96))


def test_available_geometry_cannot_select_space_outside_observed_monitor():
    with pytest.raises(DisplayError, match="available_geometry_outside_screen"):
        ScreenSnapshot(0, (-1920, 0, 1920, 1080), (-1920, 0, 1921, 1040),
                       1, (96, 96), (96, 96))


def test_distinct_simulated_scales_are_inventory_only_not_mixed_dpi_acceptance():
    monitors = (snapshot(), snapshot(1, (-1920, 0, 1920, 1080), 1.5))
    report = inventory_report(monitors)
    assert report["source"] == "deterministic_fixture"
    assert report["monitor_count"] == report["distinct_scale_count"] == 2
    assert report["mixed_scale_detected"] and not report["mixed_dpi_verified"]
    assert not inventory_report(monitors, observed=True)["mixed_dpi_verified"]


def test_one_observed_scale_cannot_establish_real_cross_monitor_acceptance():
    report = inventory_report((snapshot(),), observed=True)
    assert report["source"] == "qt_native_observation"
    assert not report["mixed_scale_detected"] and not report["mixed_dpi_verified"]


def test_duplicate_ordinals_and_unknown_monitor_objects_are_rejected():
    with pytest.raises(DisplayError):
        inventory_report((snapshot(), snapshot()))
    with pytest.raises(DisplayError):
        inventory_report((object(),))


class Screen(QObject):
    geometryChanged = Signal(object)
    availableGeometryChanged = Signal(object)
    logicalDotsPerInchChanged = Signal(float)
    physicalDotsPerInchChanged = Signal(float)

    def __init__(self, geometry=QRect(0, 0, 1920, 1080), ratio=1):
        super().__init__()
        self.bounds = geometry
        self.ratio = ratio

    def geometry(self):
        return self.bounds

    def availableGeometry(self):
        return self.bounds.adjusted(0, 0, 0, -40)

    def devicePixelRatio(self):
        return self.ratio

    def logicalDotsPerInchX(self):
        return 96

    logicalDotsPerInchY = logicalDotsPerInchX
    physicalDotsPerInchX = logicalDotsPerInchX
    physicalDotsPerInchY = logicalDotsPerInchX

    def name(self):
        raise AssertionError("monitor names must not be inspected")


class Application(QObject):
    screenAdded = Signal(object)
    screenRemoved = Signal(object)
    aboutToQuit = Signal()

    def __init__(self):
        super().__init__()
        self.selected = [Screen()]

    def screens(self):
        return self.selected


@pytest.fixture
def displays():
    qt = QApplication.instance() or QApplication([])
    app = Application()
    watcher = ScreenEvents(app)
    changes, failures = [], []
    watcher.changed.connect(lambda value: changes.append((threading.get_ident(), value)))
    watcher.failed.connect(failures.append)
    yield qt, app, watcher, changes, failures
    watcher.close()
    qt.processEvents()


def drain(qt):
    for _ in range(3):
        qt.processEvents()


def test_screen_notifications_queue_and_deduplicate_with_native_getters_on_gui_thread(displays):
    qt, app, watcher, changes, failures = displays
    app.selected[0].ratio = 1.5
    for _ in range(3):
        app.selected[0].logicalDotsPerInchChanged.emit(144)
        app.selected[0].geometryChanged.emit(app.selected[0].bounds)
    assert changes == [] and watcher.revision == 0
    drain(qt)
    assert len(changes) == 1 and watcher.revision == 1 and not failures
    assert changes[0][0] == threading.get_ident()
    assert changes[0][1]["monitors"][0]["device_pixel_ratio"] == 1.5
    app.selected[0].geometryChanged.emit(app.selected[0].bounds)
    drain(qt)
    assert len(changes) == 1


def test_screen_removed_and_close_fence_queued_and_retired_screen_updates(displays):
    qt, app, watcher, changes, _ = displays
    retired = app.selected.pop()
    app.screenRemoved.emit(retired)
    drain(qt)
    assert changes[-1][1]["monitor_count"] == 0
    retired.ratio = 2
    retired.logicalDotsPerInchChanged.emit(192)
    drain(qt)
    assert len(changes) == 1
    added = Screen(QRect(-1280, 0, 1280, 720), 1.5)
    app.selected.append(added)
    app.screenAdded.emit(added)
    watcher.close()
    drain(qt)
    assert len(changes) == 1 and watcher.report()["closed"]
    assert not watcher._timer.isActive() and not watcher._connections
    assert not watcher._screen_connections


def test_invalid_new_screen_reports_failure_without_publishing_partial_inventory(displays):
    qt, app, watcher, changes, failures = displays
    app.selected.append(Screen(QRect(0, 0, 1280, 720), float("nan")))
    app.screenAdded.emit(app.selected[-1])
    drain(qt)
    assert not changes and failures == ["display_unavailable"]
    assert watcher.revision == 0 and len(watcher.snapshots) == 1


def test_gui_thread_guard_rejects_worker_qscreen_read(displays):
    _, app, _, _, _ = displays
    errors = []

    def worker():
        try:
            screen_inventory(app)
        except DisplayError as error:
            errors.append(str(error))

    thread = threading.Thread(target=worker)
    thread.start()
    thread.join(timeout=1)
    assert not thread.is_alive() and errors == ["qt_gui_thread_required"]


def test_count_limit_prevents_partial_qscreen_inventory(displays):
    _, app, _, _, _ = displays
    app.selected = [Screen()] * 65
    with pytest.raises(DisplayError, match="display_count_limit"):
        screen_inventory(app)


def test_explicit_fixture_qscreen_inventory_does_not_read_monitor_names(displays):
    _, app, _, _, _ = displays
    values = screen_inventory(app)
    assert values == (ScreenSnapshot(0, (0, 0, 1920, 1080), (0, 0, 1920, 1040),
                                     1, (96, 96), (96, 96)),)
