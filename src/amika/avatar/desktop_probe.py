"""Native display diagnostics and optional passive hardware-event observation."""

import os
from pathlib import Path
import time

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication

from amika.core.process_lifetime import ensure_process_lifetime
from amika.desktop.display import ScreenEvents, inventory_report, plan_placement
from amika.desktop.power import PowerEvents
from amika.ui.avatar_loader import AvatarSession


def avatar_display_probe(model, data_dir, *, monitor_indices=None, observe_seconds=0,
                         timeout_ms=120000):
    """Move only the selected avatar, and sample only its owned background crop.

    Optional observation waits for native notifications. It never initiates
    system sleep, driver reset, screen reconfiguration, playback or recording.
    OS notifications remain distinct from human acceptance of physical behavior.
    """
    if (type(observe_seconds) not in (int, float) or not 0 <= observe_seconds <= 300
            or type(timeout_ms) is not int or not 1000 <= timeout_ms <= 300000):
        raise ValueError("Invalid display observation duration")
    if monitor_indices is not None and (
            not isinstance(monitor_indices, (tuple, list)) or not 1 <= len(monitor_indices) <= 8
            or any(type(index) is not int or not 0 <= index < 64 for index in monitor_indices)
            or len(set(monitor_indices)) != len(monitor_indices)):
        raise ValueError("Select up to eight distinct monitor indices")
    from .crash_fixture import _repository
    root = Path(os.path.abspath(data_dir))
    if (".." in Path(data_dir).parts or not root.is_relative_to(_repository() / ".local")
            or root.resolve() != root):
        raise ValueError("Display data must remain inside the repository's .local directory")
    ensure_process_lifetime()
    app = QApplication.instance() or QApplication(["amika-avatar-display-probe"])
    app.setQuitOnLastWindowClosed(False)
    screens = ScreenEvents(app)
    try:
        power = PowerEvents(app)
        try:
            session = AvatarSession(root / "cache/avatar-prepared")
        except Exception:
            power.close()
            raise
    except Exception:
        screens.close()
        raise
    result = {"monitor_inventory": screens.report(), "checks": [], "native_events": [],
        "gdi_exclusion_verified": False, "framebuffers_verified": False,
        "mixed_dpi_framebuffers_verified": False, "multi_monitor_dpi_verified": False,
        "all_capture_backends_verified": False, "physical_suspend_resume_verified": False,
        "driver_reset_verified": False, "physical_aec_passed": False,
        "owned_workers_stopped": False, "native_power_recoveries_observed": 0,
        "observation_seconds_requested": observe_seconds,
        "system_sleep_initiated": False, "driver_reset_initiated": False,
        "microphone_capture_started": False, "desktop_capture_sampled": False,
        "desktop_pixels_saved": False, "migration_complete": False}
    state = {"phase": "preparing", "finished": False, "activated": None,
        "position": 0, "request": None, "request_generation": None, "request_window": None,
        "targets": (), "geometry": None, "started": time.monotonic(),
        "observe_until": None, "suspended_window": None, "resume_pending": False}
    timer = QTimer()
    timer.setInterval(25)

    def finish(code=None):
        if state["finished"]:
            return
        state["finished"] = True
        if code:
            result["error_code"] = code
        session.close()
        app.quit()

    def record_event(kind, details=None):
        if len(result["native_events"]) >= 128:
            finish("native_event_limit")
            return
        result["native_events"].append({"kind": kind,
            "elapsed_seconds": round(time.monotonic() - state["started"], 3),
            "details": details or {}})

    def screen_changed(report):
        record_event("qt_screen_change", report)
        if state["phase"] != "observing":
            finish("display_changed_during_check")

    def suspended():
        state["suspended_window"] = session.window
        session.suspend()
        record_event("windows_suspend_notification")
        if state["phase"] != "observing":
            finish("display_interrupted_by_suspend")

    def resumed():
        session.resume()
        state["resume_pending"] = state["suspended_window"] is not None
        record_event("windows_resume_notification")

    screens.changed.connect(screen_changed)
    screens.failed.connect(lambda _: finish("display_unavailable"))
    power.suspended.connect(suspended)
    power.resumed.connect(resumed)
    session.ready.connect(lambda generation: state.__setitem__("activated", generation))
    session.failed.connect(lambda generation, code: finish(code)
                           if generation == session.generation else None)

    def checked(owner, generation, identity, evidence):
        if (state["finished"] or owner is not session.window or generation != session.generation
                or identity != state["request"] or owner is not state["request_window"]):
            return
        target = state["targets"][state["position"]]
        scale_matches = abs(evidence["device_pixel_ratio"] - target.device_pixel_ratio) < 1e-6
        result["checks"].append({"monitor_index": target.index,
            "expected_device_pixel_ratio": target.device_pixel_ratio,
            "monitor_scale_matches": scale_matches, "evidence": evidence})
        state["request"] = None
        if evidence["error_code"] or not scale_matches:
            finish(evidence["error_code"] or "monitor_scale_mismatch")
        else:
            state["position"] += 1
            state["phase"] = "checking"

    def tick():
        if state["finished"]:
            return
        try:
            if (time.monotonic() - state["started"]) * 1000 > timeout_ms + observe_seconds * 1000:
                finish("display_timeout")
                return
            if state["request"]:
                if (session.generation != state["request_generation"]
                        or session.window is not state["request_window"]):
                    finish("display_owner_changed")
                return
            window = session.window
            if (window is None or not window.isVisible() or state["activated"] != session.generation
                    or window.report().get("frames", 0) < 12):
                return
            if state["phase"] == "preparing":
                state["geometry"] = window.report()["geometry"]
                selected = tuple(screens.snapshots)
                if monitor_indices is not None:
                    available = {screen.index: screen for screen in selected}
                    if any(index not in available for index in monitor_indices):
                        finish("monitor_unavailable")
                        return
                    selected = tuple(available[index] for index in monitor_indices)
                if not 1 <= len(selected) <= 8:
                    finish("select_one_to_eight_monitors")
                    return
                state["targets"] = selected
                state["phase"] = "checking"
            if state["phase"] == "checking":
                if state["position"] < len(state["targets"]):
                    target = state["targets"][state["position"]]
                    left, top, width, height = target.available_geometry
                    avatar_width, avatar_height = state["geometry"][2:]
                    desired = (left + (width - avatar_width) // 2,
                               top + (height - avatar_height) // 2, avatar_width, avatar_height)
                    geometry = plan_placement(desired, target.available_geometry)
                    generation = session.generation
                    if state["request_window"] is not window:
                        window.display_checked.connect(
                            lambda identity, evidence, owner=window, owned=generation:
                            checked(owner, owned, identity, evidence))
                    state["request_window"] = window
                    state["request_generation"] = generation
                    state["request"] = window.probe_display(list(geometry))
                    if state["request"] is None:
                        finish("display_probe_rejected")
                    return
                state["phase"] = "observing"
                state["observe_until"] = time.monotonic() + observe_seconds
            if state["phase"] == "observing":
                old = state["suspended_window"]
                if state["resume_pending"] and old is not window:
                    flags = old.shutdown_flags
                    clean = (old.process.stopped and not old.resource_cleanup_error
                        and all(flags.get(key) is True for key in
                                ("window_closed", "sdk_owner_released", "snapshot_pins_released")))
                    record_event("native_power_recovery", {"native_cleanup_confirmed": clean,
                        "geometry_preserved": window.report().get("geometry") == state["geometry"],
                        "frames": window.report()["frames"]})
                    if not clean:
                        finish("unverified_native_cleanup")
                        return
                    if window.report().get("geometry") != state["geometry"]:
                        finish("resume_geometry_changed")
                        return
                    result["native_power_recoveries_observed"] += 1
                    state["resume_pending"] = False
                    state["suspended_window"] = None
                if time.monotonic() >= state["observe_until"]:
                    finish()
        except Exception:
            finish("display_probe_failed")

    timer.timeout.connect(tick)
    try:
        session.load(model)
        timer.start()
        if not state["finished"]:
            app.exec()
    except Exception:
        finish("display_probe_failed")
    finally:
        timer.stop()
        power.close()
        result["final_monitor_inventory"] = inventory_report(screens.snapshots, observed=True)
        screens.close()
        result["owned_workers_stopped"] = session.shutdown(timeout=8.0)
        result["lifecycle"] = session.lifecycle_report()
        result["native_cleanup_errors"] = list(session.native_cleanup_errors)
    good = (not result.get("error_code") and result["owned_workers_stopped"]
            and not result["native_cleanup_errors"] and bool(result["checks"])
            and len(result["checks"]) == len(state["targets"]))
    result["framebuffers_verified"] = good and all(
        check["monitor_scale_matches"] and check["evidence"]["framebuffer"]["dimensions_match"]
        and check["evidence"]["geometry_restored"] for check in result["checks"])
    result["gdi_exclusion_verified"] = good and all(
        check["evidence"]["gdi_exclusion_verified"] for check in result["checks"])
    result["mixed_dpi_framebuffers_verified"] = (result["framebuffers_verified"]
        and len({check["evidence"]["device_pixel_ratio"] for check in result["checks"]}) > 1)
    result["desktop_capture_sampled"] = any(check["evidence"]["background"]["total_pixels"] > 0
                                             for check in result["checks"])
    return result
