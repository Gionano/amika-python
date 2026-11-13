"""Verify prototype distribution boundaries; not clean-machine release acceptance."""

import argparse
import hashlib
import json
from pathlib import Path


def _qt_icu_compatibility(bundle):
    """Catch an ambient ICU DLL shadowing the Windows API used by pinned Qt."""
    internal = bundle / "_internal"
    qt = internal / "PySide6" / "Qt6Core.dll"
    icu = internal / "icuuc.dll"
    if not qt.is_file() or not icu.is_file():
        return []
    try:
        import pefile  # Supplied by the pinned PyInstaller build environment.
        with pefile.PE(str(qt)) as qt_image, pefile.PE(str(icu)) as icu_image:
            required = {symbol.name
                        for dependency in qt_image.DIRECTORY_ENTRY_IMPORT
                        if dependency.dll.lower() == b"icuuc.dll"
                        for symbol in dependency.imports if symbol.name}
            available = {symbol.name for symbol in icu_image.DIRECTORY_ENTRY_EXPORT.symbols
                         if symbol.name}
        if required - available:
            return ["Bundled ICU lacks Qt6Core exports; rebuild with an isolated DLL search PATH"]
    except Exception:
        return ["Cannot verify the bundled ICU/Qt6Core dependency"]
    return []


def audit(bundle):
    problems = []
    if not (bundle / "Amika.exe").is_file():
        problems.append("Amika.exe is missing")
    catalog = bundle / "_internal/assets/managed-engines.json"
    source_catalog = Path(__file__).resolve().parents[1] / "assets/managed-engines.json"
    if (not catalog.is_file() or not source_catalog.is_file()
            or hashlib.sha256(catalog.read_bytes()).digest() !=
            hashlib.sha256(source_catalog.read_bytes()).digest()):
        problems.append("Pinned managed-engine metadata is missing or changed")
    source_root = Path(__file__).resolve().parents[1]
    for source, destination in (("src/amika/memory/embedding/service.py", "assets/managed-runtime/service.py"),
                         ("src/amika/setup/engine_verify.py", "assets/managed-runtime/engine_verify.py"),
                         ("LICENSE", "LICENSE")):
        resource = bundle / "_internal" / destination
        if (not resource.is_file() or hashlib.sha256(resource.read_bytes()).digest()
                != hashlib.sha256((source_root / source).read_bytes()).digest()):
            problems.append(f"Authored managed-runtime resource is missing or changed: {destination}")
    # Cubism resolves these third-party resources relative to its package.
    # Collecting only the .pyd yields an initialized model but no rendered frames.
    shaders = bundle / "_internal" / "live2d" / "FrameworkShaders"
    for name in ("VertShaderSrc.vert", "FragShaderSrc.frag", "FragShaderSrcSetupMask.frag"):
        if not (shaders / name).is_file():
            problems.append(f"Required Cubism shader is missing: {name}")
    forbidden_names = {"settings.json", "secrets.dat", "setup-progress.json", "characterCard.json", ".env"}
    for path in bundle.rglob("*"):
        if not path.is_file():
            continue
        if path.name in forbidden_names or path.suffix.lower() in {
                ".moc3", ".js", ".cjs", ".mjs", ".safetensors", ".gguf", ".ckpt"}:
            problems.append(f"Forbidden distribution file: {path.relative_to(bundle).as_posix()}")
        if path.name.lower() in {"node.exe", "electron.exe", "sd-cli.exe", "7zr.exe", "7zz.exe",
                                 "python.exe"} or "qtwebengine" in path.name.lower():
            problems.append(f"Unneeded runtime: {path.relative_to(bundle).as_posix()}")
    return problems + _qt_icu_compatibility(bundle)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bundle", type=Path)
    args = parser.parse_args()
    failures = audit(args.bundle)
    print(json.dumps({"prototype_bundle_valid": not failures, "failures": failures,
                      "release_accepted": False}))
    return bool(failures)


if __name__ == "__main__":
    raise SystemExit(main())
