"""Run the explicit official-Core Qt/OpenGL rendering development check."""

import argparse
import json
import multiprocessing as mp
from pathlib import Path

from amika.avatar.native_gl_probe import _local, render_probe


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", type=Path, required=True)
    parser.add_argument("--dll", type=Path, required=True)
    parser.add_argument("--sha256", required=True)
    parser.add_argument("--shaders", type=Path, required=True)
    parser.add_argument("--data-dir", type=Path, required=True)
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--screenshot", type=Path)
    parser.add_argument("--animate", action="store_true", help="Evaluate selected assets and scripted authored animation controllers before drawing")
    args = parser.parse_args(argv)
    try:
        report = _local(str(args.report.absolute()), ".json")
        if report.exists():
            parser.error("Choose a new report")
        result = render_probe(args.model, args.dll.absolute(), args.sha256,
            args.shaders.absolute(), args.data_dir.absolute(),
            screenshot=None if args.screenshot is None else args.screenshot.absolute(),
            animate=args.animate)
        from amika.avatar.physics import _pin_cache
        with _pin_cache(report.parent, create=True):
            with report.open("x", encoding="utf-8") as output:
                json.dump(result, output, indent=2)
    except (ValueError, OSError):
        parser.error("Choose canonical repository-local SDK, report and data paths")
    print(json.dumps(result, indent=2))
    return 0 if result["valid"] else 1


if __name__ == "__main__":
    mp.freeze_support()
    raise SystemExit(main())
