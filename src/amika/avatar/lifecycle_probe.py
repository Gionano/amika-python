"""Explicit real-renderer lifecycle diagnostics with controlled Qt context teardown."""

import ctypes
from ctypes import wintypes
import os
from pathlib import Path
import time

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication

from amika.core.process_lifetime import ensure_process_lifetime
from amika.desktop.power import (PowerEvents, WM_POWERBROADCAST, PBT_APMSUSPEND,
                                 PBT_APMRESUMEAUTOMATIC)
from amika.ui.avatar_loader import AvatarSession


def avatar_lifecycle_probe(model, data_dir, *, cycles=2, timeout_ms=120000):
    """No OS suspend/GPU reset: reparent Qt and inject scoped power notifications."""
    if type(cycles) is not int or not 1 <= cycles <= 4:
        raise ValueError("Choose one to four lifecycle cycles")
    if type(timeout_ms) is not int or not 1000 <= timeout_ms <= 300000:
        raise ValueError("Lifecycle timeout is invalid")
    from .crash_fixture import _repository
    root = Path(os.path.abspath(data_dir))
    if (".." in Path(data_dir).parts or not root.is_relative_to(_repository() / ".local")
            or root.resolve() != root):
        raise ValueError("Lifecycle data must remain inside the repository's .local directory")
    ensure_process_lifetime()
    app = QApplication.instance() or QApplication(["amika-avatar-lifecycle-probe"])
    app.setQuitOnLastWindowClosed(False)
    session = AvatarSession(root / "cache/avatar-prepared")
    power = PowerEvents(app)
    power.suspended.connect(session.suspend)
    power.resumed.connect(session.resume)
    result = {"cycles": [], "context_recovery_verified": False,
              "power_notification_recovery_verified": False, "owned_workers_stopped": False,
              "physical_suspend_resume_verified": False, "driver_reset_verified": False,
              "migration_complete": False}
    state = {"phase": "baseline", "cycle": 0, "old": None,
             "geometry": None, "before_generation": None, "finished": False,
             "activated_generation": None,
             "started": time.monotonic()}
    timer = QTimer()
    timer.setInterval(25)

    def finish(code=None):
        if state["finished"]:
            return
        state["finished"] = True
        if code is not None:
            result["error_code"] = code
        session.close()
        app.quit()

    def broadcast(code):
        message = wintypes.MSG()
        message.message, message.wParam = WM_POWERBROADCAST, code
        power._filter.nativeEventFilter(b"windows_generic_MSG", ctypes.addressof(message))

    def record(name, window):
        report = window.report()
        result["cycles"][-1][name] = {"frames": report["frames"],
            "geometry": report.get("geometry"), "generation": session.generation,
            "isolated_renderer": report.get("isolated_renderer"),
            "alpha_samples": report.get("alpha_samples", {}),
            "prepared_body_parameter_count": report.get("prepared_body_parameter_count")}

    def ready_window():
        window = session.window
        if (window is None or not window.isVisible()
                or state["activated_generation"] != session.generation):
            return None
        report = window.report()
        if report.get("error_type") or report.get("resource_cleanup_error_type"):
            finish("renderer_failed")
            return None
        if report.get("frames", 0) < 12:
            return None
        return window

    def tick():
        if state["finished"]:
            return
        try:
            if (time.monotonic() - state["started"]) * 1000 >= timeout_ms:
                finish("lifecycle_timeout")
                return
            phase = state["phase"]
            if phase == "suspending":
                old = state["old"]
                if not session.is_suspended or not old.process.stopped or session._retired:
                    return
                result["cycles"][-1]["suspend_shutdown"] = dict(old.shutdown_flags)
                state["phase"] = "resuming"
                broadcast(PBT_APMRESUMEAUTOMATIC)
                return
            window = ready_window()
            if window is None:
                return
            if phase == "baseline":
                result["cycles"].append({"selection": state["cycle"]})
                record("baseline", window)
                state["geometry"] = window.report().get("geometry")
                state["old"] = window
                state["before_generation"] = session.generation
                state["phase"] = "recovering"
                if not window.probe_context_loss():
                    finish("context_probe_rejected")
            elif phase == "recovering":
                if window is state["old"] or session.generation <= state["before_generation"]:
                    return
                if window.report().get("geometry") != state["geometry"]:
                    finish("geometry_changed")
                    return
                record("context_recovered", window)
                result["cycles"][-1]["context_shutdown"] = dict(state["old"].shutdown_flags)
                state["old"] = window
                state["before_generation"] = session.generation
                state["phase"] = "suspending"
                broadcast(PBT_APMSUSPEND)
            elif phase == "resuming":
                if window is state["old"] or session.generation <= state["before_generation"]:
                    return
                if session.is_suspended or window.report().get("geometry") != state["geometry"]:
                    finish("resume_state_changed")
                    return
                record("power_resumed", window)
                state["cycle"] += 1
                if state["cycle"] == cycles:
                    finish()
                else:
                    state["phase"] = "baseline"
                    session.load(model)  # Explicit selection resets the one-attempt budget.
        except Exception:
            finish("lifecycle_probe_failed")

    session.ready.connect(lambda generation: state.__setitem__("activated_generation", generation))
    session.failed.connect(lambda generation, code: finish(code))
    timer.timeout.connect(tick)
    try:
        session.load(model)
        timer.start()
        if not state["finished"]:
            app.exec()
    except Exception:
        finish("lifecycle_probe_failed")
    finally:
        timer.stop()
        power.close()
        result["owned_workers_stopped"] = session.shutdown(timeout=8.0)
        result["lifecycle"] = session.lifecycle_report()
        result["native_cleanup_errors"] = list(session.native_cleanup_errors)
    close_keys = ("window_closed", "sdk_owner_released", "snapshot_pins_released")
    good = (not result.get("error_code") and result["owned_workers_stopped"]
            and not result["native_cleanup_errors"] and len(result["cycles"]) == cycles
            and all(all(item.get(name, {}).get(key) is True for key in close_keys)
                    for item in result["cycles"] for name in ("context_shutdown", "suspend_shutdown")))
    result["context_recovery_verified"] = good and result["lifecycle"]["automatic_recovery_succeeded"] == cycles
    result["power_notification_recovery_verified"] = good and result["lifecycle"]["resume_rebuilds"] == cycles
    return result
