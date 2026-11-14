"""Prepare or run a separate, headless official Native Core feasibility probe."""

import argparse
import json
import multiprocessing as mp
import os
from pathlib import Path
import uuid

from amika.avatar.file_worker import AvatarFileTask
from amika.avatar.model import validate_model
from amika.avatar.native_core_probe import NativeCoreProbeTask
from amika.avatar.snapshot import snapshot_placeholder


def _local_path(parser, selected, *, suffix=None):
    root = Path(__file__).resolve().parents[1] / ".local"
    path = Path(os.path.abspath(selected))
    if (".." in selected.parts or path == root or not path.is_relative_to(root)
            or path.resolve() != path or (suffix and path.suffix.casefold() != suffix)):
        parser.error("Probe storage must use canonical paths inside repository .local")
    return path


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", type=Path, required=True,
                        help="Explicitly selected .model3.json; assets are read-only")
    parser.add_argument("--report", type=Path, required=True,
                        help="New JSON report inside repository .local")
    parser.add_argument("--prepare-only", action="store_true",
                        help="Validate metadata only; no DLL, native decoding, or model copy")
    parser.add_argument("--dll", type=Path)
    parser.add_argument("--sha256", help="Reviewed SHA256 of the selected official DLL")
    parser.add_argument("--data-dir", type=Path)
    args = parser.parse_args(argv)
    report_path = _local_path(parser, args.report, suffix=".json")
    if report_path.exists():
        parser.error("Choose a new report path")
    if args.prepare_only and (args.dll is not None or args.sha256 is not None):
        parser.error("Preparation does not select or load a DLL")
    if not args.prepare_only and (args.dll is None or args.sha256 is None or args.data_dir is None):
        parser.error("Execution requires --dll, --sha256 and --data-dir")
    from amika.avatar.native_core import ABI_PROFILE, VERIFIED_HEADER_SHA256
    result = {"prepared": False, "native_core_loaded": False,
              "native_rendering_verified": False, "full_animation_parity": False,
              "abi_profile": ABI_PROFILE, "verified_header_sha256": VERIFIED_HEADER_SHA256}
    code = 1
    lease = file_task = probe = None
    try:
        descriptor = validate_model(args.model)
        result.update(prepared=True, asset_count=len(descriptor.references),
                      model_motion_groups=len(descriptor.motion_groups))
        if args.prepare_only:
            result["code"] = "prepared_only"
            code = 0
        elif VERIFIED_HEADER_SHA256 is None:
            result["code"] = "header_unverified"
            code = 2
        else:
            dll = _local_path(parser, args.dll, suffix=".dll")
            data_root = _local_path(parser, args.data_dir)
            directory = data_root / ("amika-avatar-" + uuid.uuid4().hex)
            lease = snapshot_placeholder(descriptor, data_root, directory)
            lease.journal_required = True
            # A headless Core check executes no physics; this copies immutable data.
            file_task = AvatarFileTask("snapshot", (descriptor, (), data_root, directory), timeout=30)
            if not file_task.wait(31) or not file_task.close(timeout=2):
                raise RuntimeError("Snapshot worker cleanup remains unconfirmed")
            if file_task.result is None or not file_task.result.valid:
                result["code"] = "snapshot_failed"
            else:
                lease = file_task.result.value
                result["native_core_loaded"] = None
                probe = NativeCoreProbeTask(dll, args.sha256, lease, timeout=30)
                if not probe.wait(31) or not probe.close(timeout=2):
                    raise RuntimeError("Core worker cleanup remains unconfirmed")
                checked = probe.result
                result["probe"] = checked.to_report()
                result["code"] = checked.code
                if checked.valid:
                    result["native_core_loaded"] = True
                code = 0 if checked.valid else 2
    except (ValueError, OSError):
        result["code"] = "invalid_model_or_storage"
    except RuntimeError:
        result["code"] = "cleanup_failed"
    finally:
        worker_clean = True
        for task in (probe, file_task):
            if task is not None:
                worker_clean = task.close(timeout=2) and worker_clean
        # Preserve the lease if its native/file child has not confirmed exit.
        snapshot_clean = lease is None or (worker_clean and lease.close(timeout=3))
        result["workers_stopped"] = worker_clean
        result["snapshot_cleaned"] = snapshot_clean
        if not worker_clean or not snapshot_clean:
            result["code"] = "cleanup_failed"
            code = 1
    report_path.parent.mkdir(parents=True, exist_ok=True)
    with report_path.open("x", encoding="utf-8") as output:
        json.dump(result, output, indent=2)
    print(json.dumps(result, indent=2))
    return code


if __name__ == "__main__":
    mp.freeze_support()
    raise SystemExit(main())
