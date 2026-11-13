"""Probe real isolated renderers with controlled Qt teardown and power events."""

import argparse
import json
import multiprocessing
from pathlib import Path

from amika.avatar.lifecycle_probe import avatar_lifecycle_probe


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", required=True, type=Path)
    parser.add_argument("--data-dir", required=True, type=Path)
    parser.add_argument("--report", required=True, type=Path)
    parser.add_argument("--cycles", type=int, default=2)
    args = parser.parse_args(argv)
    root = Path(__file__).resolve().parents[1] / ".local"
    output = args.report.absolute()
    if (".." in args.report.parts or not output.is_relative_to(root)
            or output.resolve() != output):
        parser.error("Reports must remain inside the repository's .local directory")
    report = avatar_lifecycle_probe(args.model, args.data_dir, cycles=args.cycles)
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps(report, indent=2))
    return 0 if report["context_recovery_verified"] and report["power_notification_recovery_verified"] else 1


if __name__ == "__main__":
    multiprocessing.freeze_support()
    raise SystemExit(main())
