"""Save deterministic native Witch keyframes from explicitly selected assets.

The probe owns one native Qt window and writes a new report and PNG directory.
It does not load normal application settings or use a physical audio device.
"""

import argparse
import json
import multiprocessing
from pathlib import Path

from amika.__main__ import _frame_probe_budget
from amika.avatar.renderer_selection import renderer_selection


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", required=True, type=Path)
    parser.add_argument("--dll", required=True, type=Path)
    parser.add_argument("--sha256", required=True)
    parser.add_argument("--shaders", required=True, type=Path)
    parser.add_argument("--bank-dir", required=True, type=Path)
    parser.add_argument("--data-dir", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--seed", type=int, default=721)
    parser.add_argument("--timeout", type=float, default=90.0)
    args = parser.parse_args(argv)
    _frame_probe_budget(args.seed, args.timeout, parser)
    from amika.avatar.character_policy import require_witch_avatar
    try:
        require_witch_avatar(args.model)
    except ValueError:
        parser.error("Choose the Witch character: Witch.model3.json or 魔女.model3.json.")
    if any(".." in path.parts or "\0" in str(path) for path in
           (args.model, args.dll, args.shaders, args.bank_dir, args.data_dir, args.output)):
        parser.error("Choose explicit frame diagnostic paths without parent traversal.")
    try:
        selection = renderer_selection({"backend": "native-core",
            "core_dll": str(args.dll.absolute()), "core_sha256": args.sha256,
            "shader_dir": str(args.shaders.absolute()),
            "bank_directory": str(args.bank_dir.absolute()), "bank": None,
            "framing": {"profile": "witch", "body_mode": "full", "show_wings": True}})
    except (ValueError, TypeError):
        parser.error("Invalid explicit renderer paths or reviewed Core SHA256.")
    from amika.avatar.frame_probe import run_frame_probe
    try:
        result = run_frame_probe(args.model.absolute(), selection,
            data_dir=args.data_dir.absolute(), output=args.output.absolute(),
            seed=args.seed, timeout=args.timeout)
    except (ValueError, RuntimeError, OSError):
        parser.error("Invalid frame diagnostic selections, paths or budget.")
    print(json.dumps(result, allow_nan=False), flush=True)
    return 0 if result.get("valid") is True else 1


if __name__ == "__main__":
    multiprocessing.freeze_support()
    raise SystemExit(main())
