"""Scoped display checks in the owned renderer, with no saved desktop pixels."""

import math
import time

from amika.desktop.display import framebuffer_evidence


BACKGROUND_RGB = (17, 73, 131)
MAX_CROP_WIDTH, MAX_CROP_HEIGHT = 512, 768


def _counts(crop):
    total = crop.width * crop.height
    blue, green, red = reversed(BACKGROUND_RGB)
    pixels, expected = crop.bgra, bytes((blue, green, red))
    matches = sum(pixels[index:index + 3] == expected
                  for index in range(0, len(pixels), 4))
    return {"background_pixels": matches, "total_pixels": total}


def capture_verified(evidence):
    """Require visible avatar evidence and its removal over a known backplate."""
    if (evidence.get("error_code") or not evidence.get("affinity_restored")
            or not evidence.get("geometry_restored")
            or not evidence.get("framebuffer", {}).get("dimensions_match")):
        return False
    background, visible, excluded = (evidence.get(key, {})
                                     for key in ("background", "unprotected", "excluded"))
    total = background.get("total_pixels", 0)
    return (total > 0 and total == visible.get("total_pixels") == excluded.get("total_pixels")
            and background.get("background_pixels", 0) / total >= 0.995
            and visible.get("background_pixels", total) / total <= 0.98
            and excluded.get("background_pixels", 0) / total >= 0.995)


def validate_display_evidence(value):
    """Admit bounded metadata only, and independently recompute the scoped pass."""
    keys = {"version", "backend", "scope", "geometry", "device_pixel_ratio", "framebuffer",
            "crop_size", "background", "unprotected", "excluded", "affinity_restored",
            "geometry_restored", "gdi_exclusion_verified", "all_capture_backends_verified",
            "error_code"}
    if type(value) is not dict or set(value) != keys:
        raise ValueError("invalid_display_evidence")
    if (value["version"] != 1 or type(value["version"]) is not int
            or value["backend"] != "gdi-bitblt-captureblt"
            or value["scope"] != "owned_avatar_central_crop"
            or value["all_capture_backends_verified"] is not False):
        raise ValueError("invalid_display_evidence")
    geometry = value["geometry"]
    if (type(geometry) is not list or len(geometry) != 4
            or any(type(item) is not int for item in geometry)
            or any(abs(item) > 100000 for item in geometry[:2])
            or any(not 64 <= item <= 2048 for item in geometry[2:])):
        raise ValueError("invalid_display_evidence")
    ratio = value["device_pixel_ratio"]
    if type(ratio) not in (float, int) or not math.isfinite(ratio) or not 0.5 <= ratio <= 8:
        raise ValueError("invalid_display_evidence")
    size = value["crop_size"]
    if (type(size) is not list or len(size) != 2
            or any(type(item) is not int for item in size)
            or not 0 <= size[0] <= MAX_CROP_WIDTH or not 0 <= size[1] <= MAX_CROP_HEIGHT):
        raise ValueError("invalid_display_evidence")
    for key in ("background", "unprotected", "excluded"):
        counts = value[key]
        if (type(counts) is not dict or set(counts) != {"background_pixels", "total_pixels"}
                or any(type(item) is not int for item in counts.values())
                or not 0 <= counts["background_pixels"] <= counts["total_pixels"]
                or counts["total_pixels"] not in (0, size[0] * size[1])):
            raise ValueError("invalid_display_evidence")
    for key in ("affinity_restored", "geometry_restored", "gdi_exclusion_verified"):
        if type(value[key]) is not bool:
            raise ValueError("invalid_display_evidence")
    code = value["error_code"]
    if code not in (None, "capture_failed", "affinity_failed", "backplate_unavailable",
                    "display_cleanup_failed", "display_changed", "framebuffer_mismatch"):
        raise ValueError("invalid_display_evidence")
    frame = value["framebuffer"]
    if type(frame) is not dict:
        raise ValueError("invalid_display_evidence")
    if frame:
        if (type(frame.get("rounding_tolerance_pixels")) is not int
                or type(frame.get("dimensions_match")) is not bool
                or frame.get("mixed_dpi_verified") is not False
                or type(frame.get("device_pixel_ratio")) not in (int, float)
                or type(frame.get("logical_size")) is not list
                or any(type(item) is not int for item in frame["logical_size"])
                or type(frame.get("expected_physical_size")) is not list
                or any(type(item) is not int for item in frame["expected_physical_size"])
                or frame != framebuffer_evidence(geometry[2:], ratio,
                                                   frame.get("observed_physical_size"))):
            raise ValueError("invalid_display_evidence")
    elif code is None:
        raise ValueError("invalid_display_evidence")
    if value["gdi_exclusion_verified"] != capture_verified(value):
        raise ValueError("invalid_display_evidence")
    return value


class NativeDisplayCheck:
    """Timed Qt stages run only in the isolated child with an owned backplate.

    GDI is allowed to stall only in this already-supervised renderer process.
    No framebuffer/desktop bytes cross IPC or enter a report.
    """

    def __init__(self, overlay, geometry, *, clock=time.monotonic):
        from PySide6.QtCore import Qt
        from PySide6.QtGui import QColor, QPalette
        from PySide6.QtWidgets import QWidget

        self.overlay, self.clock = overlay, clock
        self.original = (overlay.x(), overlay.y(), overlay.width(), overlay.height())
        self.original_opacity = overlay.windowOpacity()
        self.geometry = tuple(geometry)
        self.closed = self.done = False
        self.stage = 0
        self.crop_bounds = None
        empty = {"background_pixels": 0, "total_pixels": 0}
        self.evidence = {"version": 1, "backend": "gdi-bitblt-captureblt",
            "scope": "owned_avatar_central_crop", "geometry": list(geometry),
            "device_pixel_ratio": overlay.devicePixelRatioF(), "framebuffer": {},
            "crop_size": [0, 0], "background": dict(empty), "unprotected": dict(empty),
            "excluded": dict(empty), "affinity_restored": False, "geometry_restored": False,
            "gdi_exclusion_verified": False, "all_capture_backends_verified": False,
            "error_code": None}
        self.backplate = QWidget()
        self.backplate.setWindowTitle("Amika display diagnostic background")
        self.backplate.setWindowFlags(Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.Tool | Qt.WindowType.WindowStaysOnTopHint)
        self.backplate.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.backplate.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        palette = self.backplate.palette()
        palette.setColor(QPalette.ColorRole.Window, QColor(*BACKGROUND_RGB))
        self.backplate.setPalette(palette)
        self.backplate.setAutoFillBackground(True)
        try:
            overlay.setGeometry(*geometry)
            self.backplate.setGeometry(*geometry)
            self.backplate.show()
            self.backplate.raise_()
            overlay.raise_()
            overlay.setWindowOpacity(0)
            self.due = clock() + 0.35
        except Exception:
            self.evidence["error_code"] = "capture_failed"
            self.close()
            raise

    def _sample(self):
        from amika.desktop.capture import capture_crop, client_bounds

        overlay_bounds = client_bounds(int(self.overlay.winId()))
        backdrop_bounds = client_bounds(int(self.backplate.winId()))
        if overlay_bounds != backdrop_bounds or not self.backplate.isVisible():
            raise ValueError("backplate_unavailable")
        left, top, width, height = overlay_bounds
        crop_width, crop_height = min(width, MAX_CROP_WIDTH), min(height, MAX_CROP_HEIGHT)
        bounds = (left + (width - crop_width) // 2, top + (height - crop_height) // 2,
                  crop_width, crop_height)
        if self.crop_bounds is not None and bounds != self.crop_bounds:
            raise ValueError("display_changed")
        self.crop_bounds = bounds
        self.evidence["crop_size"] = [crop_width, crop_height]
        return _counts(capture_crop(bounds))

    def poll(self):
        if self.done or self.clock() < self.due:
            return self.done
        from amika.desktop.capture import set_capture_exclusion

        try:
            if self.stage == 0:
                ratio = self.overlay.devicePixelRatioF()
                image = self.overlay.grabFramebuffer()
                self.evidence["device_pixel_ratio"] = ratio
                self.evidence["framebuffer"] = framebuffer_evidence(
                    self.geometry[2:], ratio, (image.width(), image.height()))
                if not self.evidence["framebuffer"]["dimensions_match"]:
                    raise ValueError("framebuffer_mismatch")
                self.evidence["background"] = self._sample()
                affinity = set_capture_exclusion(int(self.overlay.winId()), False)
                if not affinity.applied or affinity.affinity != 0:
                    raise ValueError("affinity_failed")
                self.overlay.setWindowOpacity(1)
                self.overlay.raise_()
            elif self.stage == 1:
                self.evidence["unprotected"] = self._sample()
                affinity = set_capture_exclusion(int(self.overlay.winId()), True)
                if not affinity.applied or affinity.affinity != 0x11:
                    raise ValueError("affinity_failed")
            else:
                self.evidence["excluded"] = self._sample()
                self.close()
                return True
            self.stage += 1
            self.due = self.clock() + 0.35
        except Exception as error:
            self.evidence["error_code"] = ("display_cleanup_failed"
                if getattr(error, "cleanup_errors", ()) else str(error) if str(error) in (
                "affinity_failed", "backplate_unavailable", "display_changed", "framebuffer_mismatch")
                else "capture_failed")
            self.close()
        return self.done

    def close(self):
        if self.closed:
            return (self.evidence["error_code"] != "display_cleanup_failed"
                    and self.evidence["affinity_restored"] and self.evidence["geometry_restored"])
        self.closed = self.done = True
        from amika.desktop.capture import retry_capture_cleanup, set_capture_exclusion

        try:
            if not retry_capture_cleanup():
                self.evidence["error_code"] = "display_cleanup_failed"
        except Exception:
            self.evidence["error_code"] = "display_cleanup_failed"
        try:
            affinity = set_capture_exclusion(int(self.overlay.winId()), True)
            self.evidence["affinity_restored"] = affinity.applied and affinity.affinity == 0x11
            self.overlay.capture_status = {"requested": True,
                "applied": self.evidence["affinity_restored"], "affinity": affinity.affinity,
                "winerror": affinity.winerror, "physical_capture_verified": False}
        except Exception:
            self.evidence["affinity_restored"] = False
        try:
            self.overlay.setGeometry(*self.original)
            self.overlay.setWindowOpacity(self.original_opacity)
            self.overlay.raise_()
            self.evidence["geometry_restored"] = (self.original == (
                self.overlay.x(), self.overlay.y(), self.overlay.width(), self.overlay.height())
                and abs(self.overlay.windowOpacity() - self.original_opacity) < 1 / 255 + 1e-6)
        except Exception:
            self.evidence["geometry_restored"] = False
        try:
            if not self.backplate.close() or self.backplate.isVisible():
                self.evidence["error_code"] = "display_cleanup_failed"
            else:
                self.backplate.deleteLater()
        except Exception:
            self.evidence["error_code"] = "display_cleanup_failed"
        if not self.evidence["affinity_restored"] or not self.evidence["geometry_restored"]:
            self.evidence["error_code"] = "display_cleanup_failed"
        self.evidence["gdi_exclusion_verified"] = capture_verified(self.evidence)
        return self.evidence["error_code"] != "display_cleanup_failed"
