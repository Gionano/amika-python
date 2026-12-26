"""Offline, read-only setup and managed-engine diagnostics."""

from collections import defaultdict
from dataclasses import asdict
import hashlib
import json
import os
from pathlib import Path
import stat

from amika.setup.engine_hardware import EngineHardware, probe_hardware
from amika.setup.engine_manifest import (
    ENGINES, EngineManifest, EngineManifestError, load_default_manifest, read_manifest,
)
from amika.setup.engine_plan import EnginePlanError, build_engine_plan
from amika.setup.engine_storage import resolve_engine_storage_root


def _sha256_file(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _read_plain_json(path: Path) -> dict | None:
    if not path.is_file():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def _inspect_receipt(engines_root: Path, engine: str, *, verify_hashes: bool) -> dict:
    selected_path = engines_root / f"selected-{engine}.json"
    pending_path = engines_root / f"pending-{engine}.json"
    info = {
        "installed": False,
        "pending_interrupted": pending_path.is_file(),
        "plan_digest": None,
        "checked_files": 0,
        "missing_files": [],
        "size_mismatches": [],
        "hash_mismatches": [],
        "errors": [],
    }
    if not selected_path.is_file():
        return info
    try:
        pointer = _read_plain_json(selected_path)
        plan = pointer["plan"] if isinstance(pointer, dict) else None
        digest = plan.get("digest") if isinstance(plan, dict) else None
        if not isinstance(digest, str) or len(digest) != 64:
            info["errors"].append("INVALID_SELECTED_POINTER")
            return info
        info["plan_digest"] = digest
        install_dir = engines_root / "installations" / digest
        receipt_path = install_dir / "receipt.json"
        if not receipt_path.is_file():
            info["errors"].append("MISSING_RECEIPT")
            return info
        receipt = _read_plain_json(receipt_path)
        tree_files = receipt.get("tree", {}).get("files", {}) if isinstance(receipt, dict) else None
        if not isinstance(tree_files, dict) or not tree_files:
            info["errors"].append("INVALID_RECEIPT_TREE")
            return info
        tree_root = install_dir / "tree"
        for rel, expected in sorted(tree_files.items()):
            target = (tree_root / rel).resolve()
            if not target.is_relative_to(tree_root.resolve()):
                info["errors"].append(f"UNSAFE_RECEIPT_PATH:{rel}")
                continue
            if not target.is_file():
                info["missing_files"].append(rel)
                continue
            info["checked_files"] += 1
            actual_size = target.stat().st_size
            if actual_size != expected.get("size_bytes"):
                info["size_mismatches"].append(rel)
            elif verify_hashes:
                if _sha256_file(target) != expected.get("sha256"):
                    info["hash_mismatches"].append(rel)
        info["installed"] = not (
            info["errors"] or info["missing_files"] or info["size_mismatches"] or info["hash_mismatches"]
        )
    except (OSError, ValueError, KeyError, TypeError):
        info["errors"].append("UNREADABLE_INSTALL_METADATA")
    return info


def _duplicate_model_candidates(roots: tuple[Path, ...]) -> list[dict]:
    groups: dict[tuple[str, int], set[str]] = defaultdict(set)
    visited: set[str] = set()
    for root in roots:
        if not root.is_dir():
            continue
        stack = [root]
        while stack:
            current = stack.pop()
            try:
                resolved = str(current.resolve())
            except OSError:
                continue
            key = os.path.normcase(resolved)
            if key in visited:
                continue
            visited.add(key)
            try:
                with os.scandir(current) as entries:
                    for entry in entries:
                        try:
                            meta = entry.stat(follow_symlinks=False)
                        except OSError:
                            continue
                        if stat.S_ISLNK(meta.st_mode) or getattr(meta, "st_file_attributes", 0) & 0x400:
                            continue
                        if stat.S_ISDIR(meta.st_mode):
                            stack.append(Path(entry.path))
                        elif stat.S_ISREG(meta.st_mode) and meta.st_size > 0:
                            if Path(entry.name).suffix.lower() in {".gguf", ".safetensors", ".ckpt", ".onnx", ".bin"}:
                                groups[(entry.name.casefold(), meta.st_size)].add(entry.path)
            except OSError:
                continue
    return [
        {"name": name, "size_bytes": size, "count": len(paths)}
        for (name, size), paths in sorted(groups.items())
        if len(paths) > 1
    ]


def run_setup_doctor(
    data_root: Path,
    *,
    manifest: EngineManifest | None = None,
    manifest_path: Path | None = None,
    engine: str | None = None,
    variant: str | None = None,
    verify_hashes: bool = False,
    hardware: EngineHardware | None = None,
) -> dict:
    """Inspect manifest, hardware, and installed receipts without writing or networking."""
    root = Path(os.path.abspath(data_root))
    manifest_error = None
    if manifest is None:
        try:
            manifest = read_manifest(manifest_path) if manifest_path is not None else load_default_manifest()
        except (EngineManifestError, OSError) as exc:
            manifest_error = getattr(exc, "code", "MANIFEST_UNREADABLE")
    try:
        storage = resolve_engine_storage_root(root)
    except ValueError:
        return {"offline": True, "writes_performed": False, "ok": False,
                "manifest_valid": manifest is not None, "manifest_error": manifest_error,
                "storage_error": "UNSAFE_PATH", "engines": {}, "duplicate_model_candidates": []}
    hw = probe_hardware(storage) if hardware is None else hardware
    engines_root = storage / ".engines"
    target_engines = (engine,) if engine is not None else ENGINES
    engine_reports = {}
    for name in target_engines:
        entry = {"receipt": _inspect_receipt(engines_root, name, verify_hashes=verify_hashes)}
        if manifest is not None:
            try:
                plan = build_engine_plan(manifest, name, hw, variant=variant if engine == name else None)
                entry["plan"] = {
                    "variant": plan.variant,
                    "ready": plan.ready,
                    "blockers": list(plan.blockers),
                    "warnings": list(plan.warnings),
                    "download_bytes": plan.download_bytes,
                    "required_bytes": plan.required_bytes,
                    "component_count": len(plan.components),
                }
            except EnginePlanError as exc:
                entry["plan"] = {"ready": False, "blockers": [exc.code], "warnings": []}
        engine_reports[name] = entry

    duplicates = _duplicate_model_candidates((root / "models", engines_root / "installations"))
    receipt_errors = any(
        bool(rep["receipt"]["errors"] or rep["receipt"]["missing_files"]
             or rep["receipt"]["size_mismatches"] or rep["receipt"]["hash_mismatches"])
        for rep in engine_reports.values()
    )
    return {
        "offline": True,
        "writes_performed": False,
        "manifest_valid": manifest is not None,
        "manifest_error": manifest_error,
        "manifest_digest": None if manifest is None else manifest.digest,
        "hardware": asdict(hw),
        "verify_hashes": bool(verify_hashes),
        "engines": engine_reports,
        "duplicate_model_candidates": duplicates,
        "ok": manifest is not None and not receipt_errors,
    }
