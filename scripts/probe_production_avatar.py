"""Probe selected Native Core expressions, declared Diagnostic motion and lifecycle.

Motion command/event checks opt in only when the explicitly selected model
declares the known Diagnostic group. Ordinary models retain their existing route.
No audio device or model-authored event text is executed.
"""

import argparse
import json
import multiprocessing
import os
from pathlib import Path

from PySide6.QtWidgets import QApplication

from amika.avatar.production_probe import _local_path, run_production_probe
from amika.core.paths import AppPaths
from amika.core.process_lifetime import ensure_process_lifetime


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", required=True, type=Path)
    parser.add_argument("--switch-model", action="append", default=[], type=Path)
    parser.add_argument("--dll", required=True, type=Path)
    parser.add_argument("--sha256", required=True)
    parser.add_argument("--shaders", required=True, type=Path)
    parser.add_argument("--bank-dir", type=Path)
    parser.add_argument("--avatar-profile", choices=("witch",), default="witch")
    parser.add_argument("--data-dir", required=True, type=Path)
    parser.add_argument("--report", required=True, type=Path)
    parser.add_argument("--screenshot", type=Path)
    parser.add_argument("--timeout", type=float, default=90.0)
    args = parser.parse_args(argv)
    try:
        from amika.avatar.character_policy import require_witch_avatar
        for model in (args.model, *args.switch_model):
            require_witch_avatar(model)
        report_path = _local_path(args.report)
        if report_path.suffix.lower() != ".json" or report_path.exists():
            raise ValueError("Choose a new production probe JSON report.")
        root = _local_path(args.data_dir)
        if args.screenshot is not None:
            _local_path(args.screenshot, screenshot=True)
        for path in (args.dll, args.shaders, args.bank_dir):
            if path is not None and ".." in path.parts:
                raise ValueError("Select native artifacts without parent traversal.")
        selection = {"backend": "native-core",
            "core_dll": os.path.abspath(args.dll), "core_sha256": args.sha256,
            "shader_dir": os.path.abspath(args.shaders),
            "bank_directory": None if args.bank_dir is None else os.path.abspath(args.bank_dir),
            "bank": None, "framing": {"profile": args.avatar_profile,
                "show_wings": True, "body_mode": "full"}}
        from amika.avatar.renderer_selection import renderer_selection
        selection = renderer_selection(selection)
        if not 5 <= args.timeout <= 300 or len(args.switch_model) > 8:
            raise ValueError("Choose a 5..300-second timeout and at most eight replacements.")
    except (ValueError, OSError, RuntimeError) as error:
        parser.error(str(error))
    ensure_process_lifetime()
    app = QApplication.instance() or QApplication(["amika-production-probe"])
    paths = AppPaths(root).ensure()
    result = run_production_probe(app, paths, args.model, selection,
        switch_models=args.switch_model, timeout=args.timeout, screenshot=args.screenshot)
    from amika.avatar.physics import _pin_cache
    with _pin_cache(report_path.parent, create=True):
        with report_path.open("x", encoding="utf-8") as destination:
            json.dump(result, destination, indent=2)
    print(json.dumps(result, indent=2))
    return 0 if result["valid"] else 1


if __name__ == "__main__":
    multiprocessing.freeze_support()
    raise SystemExit(main())
