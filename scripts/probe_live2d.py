"""Explicit native-render probe using temporary private asset snapshots."""

import argparse
import json
import math
import multiprocessing
from pathlib import Path
import sys

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication

from amika.avatar.binding import binding_audit
from amika.ui.avatar_loader import AvatarSession


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", type=Path, required=True)
    parser.add_argument("--switch-model", type=Path, action="append", default=[],
                        help="Explicit next model; repeat for isolated-renderer switching.")
    parser.add_argument("--seconds", type=float, default=4.0, help="Probe duration per model.")
    parser.add_argument("--report", type=Path)
    parser.add_argument("--screenshot", type=Path)
    parser.add_argument("--data-dir", type=Path,
                        default=Path(__file__).resolve().parents[1] / ".local/native-audit/data")
    args = parser.parse_args()
    if not math.isfinite(args.seconds) or args.seconds <= 0 or args.seconds > 120:
        parser.error("seconds must be between 0 and 120")
    if len(args.switch_model) > 8:
        parser.error("select at most eight model switches per probe")
    app = QApplication(sys.argv[:1])
    session = AvatarSession(args.data_dir / "cache/avatar-prepared", prototype_motion=True)
    overlay = None
    result = {"binding": binding_audit(), "models": [], "switches": [],
              "selected_model_count": 1 + len(args.switch_model)}
    finished = False
    stage = 0
    expression_selected = False
    awaiting = True

    def has_model():
        if overlay is None:
            return False
        return getattr(overlay, "render_ready", bool(getattr(overlay, "model", None)))

    def snapshot():
        if overlay is None or awaiting:
            return
        render = overlay.report()
        if has_model() and not overlay.render_error:
            image = overlay.grabFramebuffer()
            # grabFramebuffer may render a fresh frame. Capture counters after it.
            render = overlay.report()
            render["framebuffer_image_size"] = [image.width(), image.height()]
            # Sample alpha to detect all-transparent or fully-opaque output.
            values = [image.pixelColor(x, y).alpha()
                      for y in range(0, image.height(), 8)
                      for x in range(0, image.width(), 8)]
            render["alpha_samples"] = {"zero": values.count(0),
                "opaque": values.count(255), "partial": sum(0 < a < 255 for a in values)}
            if args.screenshot and stage == len(args.switch_model):
                args.screenshot.parent.mkdir(parents=True, exist_ok=True)
                if not image.save(str(args.screenshot)):
                    raise OSError("The framebuffer image could not be saved.")
        result["render"] = render
        result["models"].append({"selection_index": stage, "render": render,
                                 "expression_selected": expression_selected})

    def finish():
        nonlocal finished
        if finished:
            return
        finished = True
        try:
            if not result["models"] or result["models"][-1]["selection_index"] != stage:
                snapshot()
        except Exception as error:
            result["probe_error_type"] = type(error).__name__
        finally:
            try:
                session.close()
            except Exception as error:
                result["close_error_type"] = type(error).__name__
            finally:
                try:
                    result["shutdown"] = {
                        "window_closed": overlay is None or not overlay.isVisible(),
                        "sdk_owner_released": overlay is None or not overlay._owns_sdk,
                        "cleanup_error_type": (overlay.resource_cleanup_error
                                               if overlay is not None else None),
                    }
                finally:
                    app.quit()

    def expression(expected_stage):
        nonlocal expression_selected
        if not finished and not awaiting and stage == expected_stage and has_model():
            try:
                names = (overlay.get_expressions() if hasattr(overlay, "get_expressions")
                         else overlay.model.native.GetExpressions())
                if names:
                    overlay.set_expression(names[0])
                    if not hasattr(overlay, "expression_applied"):
                        expression_selected = True
                        result["expression_selected"] = True
            except Exception as error:
                result["probe_error_type"] = type(error).__name__
                finish()

    def schedule_stage():
        expected_stage = stage
        QTimer.singleShot(round(min(1.0, args.seconds / 2) * 1000),
                          lambda: expression(expected_stage))
        QTimer.singleShot(round(args.seconds * 1000), next_stage)

    def next_stage():
        nonlocal stage, expression_selected, awaiting
        if finished:
            return
        try:
            snapshot()
        except Exception as error:
            result["probe_error_type"] = type(error).__name__
            finish()
            return
        if overlay.render_error or stage >= len(args.switch_model):
            finish()
            return
        try:
            awaiting = True
            session.load(args.switch_model[stage])
        except Exception as error:
            result["switches"].append({"from_selection": stage,
                "to_selection": stage + 1, "succeeded": False,
                "error_type": type(error).__name__,
                "active_generation": session.generation})
            finish()
            return
    def ready(generation):
        nonlocal overlay, stage, expression_selected, awaiting
        if finished or generation != session.generation or not awaiting:
            return
        overlay = session.window
        if hasattr(overlay, "expression_applied"):
            expected = generation

            def applied(name):
                nonlocal expression_selected
                if not finished and expected == session.generation and not awaiting:
                    expression_selected = True
                    result["expression_selected"] = True

            overlay.expression_applied.connect(applied)
        if result["models"]:
            result["switches"].append({"from_selection": stage,
                "to_selection": stage + 1, "succeeded": True,
                "active_generation": generation})
            stage += 1
        expression_selected = False
        awaiting = False
        schedule_stage()

    def failed(generation, code):
        if finished or generation != session.generation:
            return
        result["probe_failure_code"] = code
        if result["models"]:
            result["switches"].append({"from_selection": stage,
                "to_selection": stage + 1, "succeeded": False,
                "failure_code": code, "active_generation": generation})
        finish()

    session.ready.connect(ready)
    session.failed.connect(failed)
    session.load(args.model)
    # Fail closed if initialization never reaches either signal.
    def timed_out():
        if finished:
            return
        result["probe_failure_code"] = "timeout"
        finish()

    QTimer.singleShot(round((60 + args.seconds) * result["selected_model_count"] * 1000), timed_out)
    app.exec()
    if not finished:
        finish()
    result["shutdown"]["owned_avatar_workers_stopped"] = session.shutdown(timeout=3.0)
    if overlay is not None:
        result["shutdown"].update(window_closed=not overlay.isVisible(),
            sdk_owner_released=not overlay._owns_sdk,
            cleanup_error_type=overlay.resource_cleanup_error)
    closed_cleanly = (result["shutdown"]["window_closed"]
                      and result["shutdown"]["sdk_owner_released"]
                      and not result["shutdown"]["cleanup_error_type"]
                      and result["shutdown"]["owned_avatar_workers_stopped"]
                      and not result.get("close_error_type"))
    switching_verified = bool(args.switch_model) and (
        closed_cleanly and not result.get("probe_error_type") and not result.get("probe_failure_code")
        and len(result["models"]) == result["selected_model_count"]
        and len(result["switches"]) == len(args.switch_model)
        and all(item["succeeded"] for item in result["switches"])
        and all(item["render"]["frames"] > 0 and not item["render"]["error_type"]
                and not item["render"]["resource_cleanup_error_type"]
                and item["render"].get("alpha_samples", {}).get("zero", 0) > 0
                and (item["render"].get("alpha_samples", {}).get("opaque", 0)
                     + item["render"].get("alpha_samples", {}).get("partial", 0)) > 0
                for item in result["models"]))
    isolated = bool(result["models"]) and all(
        item["render"].get("isolated_renderer") for item in result["models"])
    result["isolated_process_switch_verified"] = switching_verified and isolated
    result["same_process_switch_verified"] = switching_verified and not isolated
    if args.report:
        try:
            args.report.parent.mkdir(parents=True, exist_ok=True)
            args.report.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
        except OSError as error:
            result["report_error_type"] = type(error).__name__
    print(json.dumps(result, indent=2))
    success = (result.get("render", {}).get("frames", 0) > 0
               and not result["render"]["error_type"]
               and not result["render"]["resource_cleanup_error_type"]
               and closed_cleanly and not result.get("probe_error_type")
               and not result.get("probe_failure_code")
               and not result.get("report_error_type"))
    if args.switch_model:
        success = success and switching_verified
    return 0 if success else 1


if __name__ == "__main__":
    multiprocessing.freeze_support()
    raise SystemExit(main())
