"""Renderer display-evidence fixtures; no desktop pixels or native model loaded."""

from copy import deepcopy
from types import SimpleNamespace

import pytest

from amika.avatar import display_probe
from amika.desktop import capture
from amika.desktop.display import framebuffer_evidence


def evidence(*, size=(120, 150)):
    total = size[0] * size[1]
    return {
        "version": 1, "backend": "gdi-bitblt-captureblt",
        "scope": "owned_avatar_central_crop", "geometry": [200, 250, 80, 100],
        "device_pixel_ratio": 1.5,
        "framebuffer": framebuffer_evidence((80, 100), 1.5, (120, 150)),
        "crop_size": list(size),
        "background": {"background_pixels": total, "total_pixels": total},
        "unprotected": {"background_pixels": total * 9 // 10, "total_pixels": total},
        "excluded": {"background_pixels": total, "total_pixels": total},
        "affinity_restored": True, "geometry_restored": True,
        "gdi_exclusion_verified": True, "all_capture_backends_verified": False,
        "error_code": None,
    }


def test_valid_scoped_metadata_recomputes_pass_without_general_capture_or_dpi_claims():
    value = evidence()
    assert display_probe.validate_display_evidence(value) == value
    assert display_probe.capture_verified(value)
    assert not value["all_capture_backends_verified"]
    assert not value["framebuffer"]["mixed_dpi_verified"]
    assert not any(type(item) is bytes for item in value.values())


@pytest.mark.parametrize("background,visible,excluded,expected", [
    (995, 980, 995, True), (994, 980, 995, False),
    (995, 981, 995, False), (995, 980, 994, False),
    (1000, 1000, 1000, False), (0, 0, 0, False),
])
def test_visibility_and_background_restoration_are_both_required(
        background, visible, excluded, expected):
    value = evidence(size=(100, 10))
    for key, count in zip(("background", "unprotected", "excluded"),
                          (background, visible, excluded)):
        value[key]["background_pixels"] = count
    assert display_probe.capture_verified(value) is expected


@pytest.mark.parametrize("field,value", [
    ("error_code", "capture_failed"), ("affinity_restored", False),
    ("geometry_restored", False),
])
def test_cleanup_or_operational_failure_cannot_become_capture_acceptance(field, value):
    report = evidence()
    report[field] = value
    assert not display_probe.capture_verified(report)
    report["gdi_exclusion_verified"] = False
    assert display_probe.validate_display_evidence(report) == report


def test_matching_no_avatar_baseline_cannot_be_claimed_as_exclusion():
    value = evidence()
    value["unprotected"] = dict(value["background"])
    with pytest.raises(ValueError, match="invalid_display_evidence"):
        display_probe.validate_display_evidence(value)
    value["gdi_exclusion_verified"] = False
    assert display_probe.validate_display_evidence(value) == value


@pytest.mark.parametrize("field,bad", [
    ("version", True), ("version", 2), ("backend", "windows-graphics-capture"),
    ("scope", "whole_desktop"), ("geometry", (200, 250, 80, 100)),
    ("geometry", [True, 250, 80, 100]), ("geometry", [100001, 250, 80, 100]),
    ("geometry", [200, 250, 63, 100]), ("geometry", [200, 250, 80, 2049]),
    ("device_pixel_ratio", True), ("device_pixel_ratio", float("nan")),
    ("device_pixel_ratio", float("inf")), ("device_pixel_ratio", 8.01),
    ("crop_size", [513, 150]), ("crop_size", [120, 769]),
    ("crop_size", [120.0, 150]), ("crop_size", [True, 150]),
    ("background", {"background_pixels": True, "total_pixels": 18000}),
    ("background", {"background_pixels": 18001, "total_pixels": 18000}),
    ("background", {"background_pixels": 4, "total_pixels": 5}),
    ("background", {"background_pixels": 18000, "total_pixels": 18000, "pixels": b"x"}),
    ("affinity_restored", 1), ("geometry_restored", 1), ("gdi_exclusion_verified", 1),
    ("all_capture_backends_verified", True), ("error_code", "secret-bearing arbitrary error"),
])
def test_bounded_wire_admission_refuses_wrong_types_limits_and_extra_data(field, bad):
    value = evidence()
    value[field] = bad
    with pytest.raises(ValueError):
        display_probe.validate_display_evidence(value)


def test_wire_admission_rejects_missing_or_unrecognized_top_level_fields():
    extra = evidence()
    extra["desktop_pixels"] = b"private"
    missing = evidence()
    del missing["error_code"]
    for value in (None, [], extra, missing):
        with pytest.raises(ValueError):
            display_probe.validate_display_evidence(value)


@pytest.mark.parametrize("bad_frame", [None, False, 0, [], ""])
def test_failed_reports_still_require_a_dictionary_framebuffer(bad_frame):
    value = evidence()
    value.update(framebuffer=bad_frame, error_code="capture_failed", gdi_exclusion_verified=False)
    with pytest.raises(ValueError, match="invalid_display_evidence"):
        display_probe.validate_display_evidence(value)


@pytest.mark.parametrize("field,bad", [
    ("rounding_tolerance_pixels", True), ("dimensions_match", 1),
    ("mixed_dpi_verified", 0), ("logical_size", [80.0, 100]),
    ("observed_physical_size", [True, 150]),
])
def test_nested_framebuffer_metadata_requires_exact_types(field, bad):
    value = evidence()
    value["framebuffer"][field] = bad
    with pytest.raises(ValueError):
        display_probe.validate_display_evidence(value)


def test_framebuffer_match_is_recomputed_from_observed_pixels():
    value = evidence()
    value["framebuffer"]["observed_physical_size"] = [80, 100]
    with pytest.raises(ValueError):
        display_probe.validate_display_evidence(value)


class Clock:
    def __init__(self):
        self.now = 0

    def __call__(self):
        return self.now

    def advance(self):
        self.now += 0.36


class FakePalette:
    def setColor(self, *_):
        pass


class FakeBackplate:
    def __init__(self):
        self.geometry = (0, 0, 1, 1)
        self.visible = False
        self.closed = self.deleted = False
        self.fail_close = self.reject_close = False
        self.raises = 0

    def setWindowTitle(self, *_):
        pass

    def setWindowFlags(self, *_):
        pass

    def setAttribute(self, *_):
        pass

    def palette(self):
        return FakePalette()

    def setPalette(self, *_):
        pass

    def setAutoFillBackground(self, *_):
        pass

    def setGeometry(self, *geometry):
        self.geometry = tuple(geometry)

    def show(self):
        self.visible = True

    def raise_(self):
        self.raises += 1

    def isVisible(self):
        return self.visible

    def winId(self):
        return 202

    def close(self):
        if self.fail_close:
            raise RuntimeError("fixture close failure")
        if self.reject_close:
            return False
        self.closed = True
        self.visible = False
        return True

    def deleteLater(self):
        self.deleted = True


class FakeOverlay:
    def __init__(self):
        self.original = self.geometry = (50, 60, 100, 120)
        self.original_opacity = self.opacity = 0.73
        self.ratio = 1.5
        self.capture_status = {}
        self.calls = []
        self.framebuffer_override = None
        self.fail_geometry_restore = False
        self.fail_opacity_restore = self.ignore_opacity_restore = False

    def x(self):
        return self.geometry[0]

    def y(self):
        return self.geometry[1]

    def width(self):
        return self.geometry[2]

    def height(self):
        return self.geometry[3]

    def windowOpacity(self):
        return self.opacity

    def devicePixelRatioF(self):
        return self.ratio

    def setGeometry(self, *geometry):
        self.calls.append(("geometry", tuple(geometry)))
        if self.fail_geometry_restore and tuple(geometry) == self.original:
            raise RuntimeError("fixture geometry failure")
        self.geometry = tuple(geometry)

    def setWindowOpacity(self, opacity):
        self.calls.append(("opacity", opacity))
        if opacity == self.original_opacity:
            if self.fail_opacity_restore:
                raise RuntimeError("fixture opacity failure")
            if self.ignore_opacity_restore:
                return
        self.opacity = opacity

    def raise_(self):
        self.calls.append(("raise",))

    def winId(self):
        return 101

    def grabFramebuffer(self):
        width, height = self.framebuffer_override or (round(self.width() * self.ratio),
                                                     round(self.height() * self.ratio))
        return SimpleNamespace(width=lambda: width, height=lambda: height)


class CaptureAdapters:
    def __init__(self, overlay, backplate):
        self.overlay, self.backplate = overlay, backplate
        self.affinity_calls = []
        self.samples = []
        self.capture_failure_at = None
        self.cleanup_failure_at = None
        self.fail_affinity_at = None
        self.background_fractions = (1, 0.9, 1)
        self.position_offset = 0
        self.backplate_offset = 0
        self.retained_cleanup = False
        self.cleanup_retries = 0

    def affinity(self, hwnd, enabled):
        assert hwnd == 101
        index = len(self.affinity_calls)
        self.affinity_calls.append(enabled)
        return SimpleNamespace(applied=index != self.fail_affinity_at,
                               affinity=0x11 if enabled else 0, winerror=0)

    def bounds(self, hwnd):
        geometry = self.overlay.geometry if hwnd == 101 else self.backplate.geometry
        ratio = self.overlay.ratio
        left, top, width, height = (round(item * ratio) for item in geometry)
        return (left + self.position_offset + (self.backplate_offset if hwnd == 202 else 0),
                top, width, height)

    def crop(self, bounds):
        index = len(self.samples)
        self.samples.append(bounds)
        if index == self.capture_failure_at:
            raise capture.CaptureError("capture_failed")
        if index == self.cleanup_failure_at:
            self.retained_cleanup = True
            raise capture.CaptureError("capture_cleanup_failed",
                                       cleanup_errors=("release_screen_failed",))
        width, height = bounds[2:]
        count = round(width * height * self.background_fractions[index])
        blue, green, red = reversed(display_probe.BACKGROUND_RGB)
        pixels = bytes((blue, green, red, 251)) * count
        pixels += b"\x00\x00\xff\x00" * (width * height - count)
        return capture.DesktopCrop(bounds, width, height, pixels)

    def retry_cleanup(self):
        self.cleanup_retries += 1
        return not self.retained_cleanup


@pytest.fixture
def check(monkeypatch):
    from PySide6 import QtWidgets

    clock, overlay, backplate = Clock(), FakeOverlay(), FakeBackplate()
    adapters = CaptureAdapters(overlay, backplate)
    monkeypatch.setattr(QtWidgets, "QWidget", lambda: backplate)
    monkeypatch.setattr(capture, "capture_crop", adapters.crop)
    monkeypatch.setattr(capture, "client_bounds", adapters.bounds)
    monkeypatch.setattr(capture, "set_capture_exclusion", adapters.affinity)
    monkeypatch.setattr(capture, "retry_capture_cleanup", adapters.retry_cleanup)
    value = display_probe.NativeDisplayCheck(overlay, (200, 250, 80, 100), clock=clock)
    yield value, clock, overlay, backplate, adapters
    value.close()


def finish(check):
    value, clock, *_ = check
    for _ in range(3):
        clock.advance()
        value.poll()
        if value.done:
            break
    return value.evidence


def test_renderer_stages_background_visible_avatar_and_exclusion_then_restores_everything(check):
    value, clock, overlay, backplate, adapters = check
    assert overlay.opacity == 0 and backplate.visible
    assert not value.poll() and adapters.samples == []
    clock.advance()
    assert not value.poll() and overlay.opacity == 1
    assert value.evidence["background"]["background_pixels"] == 18000
    clock.advance()
    assert not value.poll()
    assert value.evidence["unprotected"]["background_pixels"] == 16200
    clock.advance()
    assert value.poll()
    assert adapters.affinity_calls == [False, True, True]
    assert adapters.samples == [(300, 375, 120, 150)] * 3
    assert overlay.geometry == overlay.original and overlay.opacity == overlay.original_opacity
    assert backplate.closed and backplate.deleted
    assert value.evidence["affinity_restored"] and value.evidence["geometry_restored"]
    assert value.evidence["gdi_exclusion_verified"]
    assert not overlay.capture_status["physical_capture_verified"]
    assert display_probe.validate_display_evidence(value.evidence) == value.evidence


@pytest.mark.parametrize("fractions", [(1, 1, 1), (0.5, 0.5, 1), (1, 0.9, 0.9)])
def test_absent_avatar_or_unreliable_backplate_or_failed_exclusion_never_passes(check, fractions):
    _, _, _, _, adapters = check
    adapters.background_fractions = fractions
    report = finish(check)
    assert not report["gdi_exclusion_verified"]
    assert display_probe.validate_display_evidence(report) == report


@pytest.mark.parametrize("failure_stage", [0, 1, 2])
def test_capture_failure_at_each_stage_restores_affinity_geometry_and_opacity(check, failure_stage):
    value, _, overlay, backplate, adapters = check
    adapters.capture_failure_at = failure_stage
    report = finish(check)
    assert report["error_code"] == "capture_failed"
    assert adapters.affinity_calls[-1] is True
    assert overlay.geometry == overlay.original and overlay.opacity == overlay.original_opacity
    assert backplate.closed and backplate.deleted
    assert not report["gdi_exclusion_verified"]
    assert display_probe.validate_display_evidence(report) == report
    before = (list(adapters.samples), list(adapters.affinity_calls))
    assert value.poll() and value.close()
    assert before == (adapters.samples, adapters.affinity_calls)


def test_framebuffer_mismatch_stops_before_desktop_sampling_and_restores_window(check):
    _, _, overlay, backplate, adapters = check
    overlay.framebuffer_override = (80, 100)
    report = finish(check)
    assert report["error_code"] == "framebuffer_mismatch"
    assert not report["framebuffer"]["dimensions_match"]
    assert adapters.samples == [] and adapters.affinity_calls == [True]
    assert overlay.geometry == overlay.original and backplate.closed
    assert display_probe.validate_display_evidence(report) == report


def test_backplate_must_be_visible_and_share_exact_native_client_bounds(check):
    _, _, _, _, adapters = check
    adapters.backplate_offset = 1
    report = finish(check)
    assert report["error_code"] == "backplate_unavailable"
    assert adapters.samples == [] and not report["gdi_exclusion_verified"]


def test_native_central_crop_is_bounded_independently_of_large_scaled_window(check):
    value, _, overlay, backplate, adapters = check
    overlay.geometry = backplate.geometry = (200, 250, 600, 800)
    counts = value._sample()
    assert adapters.samples == [(494, 591, 512, 768)]
    assert value.evidence["crop_size"] == [512, 768]
    assert counts["total_pixels"] == 512 * 768


def test_invisible_backplate_never_samples_other_desktop_pixels(check):
    _, _, _, backplate, adapters = check
    backplate.visible = False
    report = finish(check)
    assert report["error_code"] == "backplate_unavailable" and adapters.samples == []


def test_native_crop_position_change_during_stages_fails_instead_of_comparing_different_pixels(check):
    value, clock, overlay, backplate, adapters = check
    clock.advance()
    assert not value.poll()
    adapters.position_offset = 1
    clock.advance()
    assert value.poll()
    assert value.evidence["error_code"] == "display_changed"
    assert len(adapters.samples) == 1
    assert overlay.geometry == overlay.original and backplate.closed


@pytest.mark.parametrize("affinity_stage", [0, 1])
def test_affinity_admission_failure_restores_production_protection(check, affinity_stage):
    _, _, overlay, _, adapters = check
    adapters.fail_affinity_at = affinity_stage
    report = finish(check)
    assert report["error_code"] == "affinity_failed"
    assert adapters.affinity_calls[-1] is True and overlay.capture_status["applied"]
    assert not report["gdi_exclusion_verified"]


def test_affinity_restore_failure_prevents_a_successful_exclusion_claim(check):
    _, _, overlay, backplate, adapters = check
    adapters.fail_affinity_at = 2
    report = finish(check)
    assert report["error_code"] == "display_cleanup_failed"
    assert not report["affinity_restored"] and not report["gdi_exclusion_verified"]
    assert not overlay.capture_status["applied"] and backplate.closed


@pytest.mark.parametrize("flag", ["fail_geometry_restore", "fail_opacity_restore"])
def test_window_restore_exception_remains_visible_as_cleanup_failure(check, flag):
    _, _, overlay, backplate, _ = check
    setattr(overlay, flag, True)
    report = finish(check)
    assert report["error_code"] == "display_cleanup_failed"
    assert not report["geometry_restored"] and not report["gdi_exclusion_verified"]
    assert backplate.closed and backplate.deleted


def test_silently_failed_opacity_restore_cannot_claim_restored_window(check):
    _, _, overlay, _, _ = check
    overlay.ignore_opacity_restore = True
    report = finish(check)
    assert report["error_code"] == "display_cleanup_failed"
    assert not report["geometry_restored"] and not report["gdi_exclusion_verified"]


@pytest.mark.parametrize("flag", ["fail_close", "reject_close"])
def test_backplate_close_exception_or_rejection_is_retained_cleanup_failure(check, flag):
    _, _, _, backplate, _ = check
    setattr(backplate, flag, True)
    report = finish(check)
    assert report["error_code"] == "display_cleanup_failed"
    assert not report["gdi_exclusion_verified"]


def test_gdi_failed_release_remains_reachable_and_cannot_pass_display_check(check):
    _, _, overlay, backplate, adapters = check
    adapters.cleanup_failure_at = 1
    report = finish(check)
    assert adapters.retained_cleanup
    assert report["error_code"] == "display_cleanup_failed"
    assert adapters.cleanup_retries == 1
    assert not report["gdi_exclusion_verified"]
    assert overlay.geometry == overlay.original and overlay.capture_status["applied"]
    assert backplate.closed


@pytest.mark.parametrize("failure", ["reject_close", "gdi"])
def test_repeated_close_keeps_failed_cleanup_false(check, failure):
    value, _, _, backplate, adapters = check
    if failure == "gdi":
        adapters.cleanup_failure_at = 1
    else:
        backplate.reject_close = True
    report = finish(check)
    assert report["error_code"] == "display_cleanup_failed"
    assert not value.close()
    assert not value.close()


def test_cancel_before_sampling_restores_window_without_capture_or_replacement(check):
    value, _, overlay, backplate, adapters = check
    assert value.close()
    assert value.done and value.closed
    assert adapters.samples == [] and adapters.affinity_calls == [True]
    assert overlay.geometry == overlay.original and overlay.opacity == overlay.original_opacity
    assert backplate.closed and not value.evidence["gdi_exclusion_verified"]


def test_closed_check_does_not_repeat_native_affinity_or_capture_operations(check):
    value, _, _, _, adapters = check
    finish(check)
    before = deepcopy((adapters.samples, adapters.affinity_calls))
    for _ in range(3):
        assert value.close() and value.poll()
    assert (adapters.samples, adapters.affinity_calls) == before
