"""Inspect public Cubism availability; full-renderer acceptance stays separate."""

import argparse
import json
import os
from pathlib import Path

from amika.avatar.capabilities import audit_cubism, require_renderer_contract, CubismCapabilityError


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", type=Path)
    parser.add_argument("--require-renderer-contract", action="store_true",
                        help="Exit 2 while the full renderer contract remains unverified")
    args = parser.parse_args(argv)
    if args.report is not None:
        root = Path(__file__).resolve().parents[1] / ".local"
        target = Path(os.path.abspath(args.report))
        if (".." in args.report.parts or not target.is_relative_to(root) or target == root
                or target.resolve() != target or target.suffix.casefold() != ".json"):
            parser.error("Reports must be JSON inside the repository's .local directory")
    audit = audit_cubism()
    report = audit.to_report()
    if args.report is not None:
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open("x", encoding="utf-8") as output:
                json.dump(report, output, indent=2)
        except OSError:
            parser.error("The new audit report could not be saved")
    print(json.dumps(report, indent=2))
    if not audit.inspected:
        return 1
    if args.require_renderer_contract:
        try:
            require_renderer_contract(audit)
        except CubismCapabilityError:
            return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
