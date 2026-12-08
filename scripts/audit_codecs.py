"""Inspect live PyAV and Qt FFmpeg DLLs shipped in a frozen Windows bundle."""

import argparse
import base64
import ctypes
from ctypes import wintypes
from hashlib import file_digest
from importlib.metadata import distribution
import json
import os
from pathlib import Path
import subprocess
import sys

import pefile

from check_bundle import QT_FFMPEG_DLL_SHA256


FAMILIES = {"pyav": ("av.libs", "av"), "qt": ("PySide6", "PySide6-Addons")}
COMPONENTS = ("avcodec", "avdevice", "avfilter", "avformat", "avutil", "swresample", "swscale")
CODEC_NAMES = ("libx264", "libx264rgb", "libx265", "h264", "hevc", "mp3", "opus", "pcm_s16le")
FORBIDDEN_ENCODERS = ("libx264", "libx264rgb", "libx265")
REQUIRED_LGPL = "LGPL version 2.1 or later"


def file_sha256(path: Path) -> str:
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def pe_imports(path: Path) -> list[str]:
    with pefile.PE(str(path), fast_load=True) as image:
        image.parse_data_directories(directories=[
            pefile.DIRECTORY_ENTRY["IMAGE_DIRECTORY_ENTRY_IMPORT"],
            pefile.DIRECTORY_ENTRY["IMAGE_DIRECTORY_ENTRY_DELAY_IMPORT"],
        ])
        return sorted({
            item.dll.decode("ascii")
            for key in ("DIRECTORY_ENTRY_IMPORT", "DIRECTORY_ENTRY_DELAY_IMPORT")
            for item in getattr(image, key, ())
        })


def wheel_owner_index(packages=("av", "PySide6", "PySide6-Addons", "PySide6-Essentials", "PySide6-Pdf")):
    index = {}
    for name in packages:
        metadata = distribution(name)
        for entry in metadata.files or ():
            if entry.hash and entry.hash.mode == "sha256":
                raw = base64.urlsafe_b64decode(entry.hash.value + "=" * (-len(entry.hash.value) % 4))
                index[entry.as_posix().casefold()] = (raw.hex(), f"{name} {metadata.version}")
    return index


def candidate_owner_index(candidate: Path) -> dict[str, tuple[str, str]]:
    report = json.loads((candidate / "notices/BUILD.json").read_text(encoding="utf-8"))
    dlls = report["dll_sha256"]
    return {f"av.libs/{name}".casefold(): (sha.lower(), "av 16.1.0 (codec-candidate)")
            for name, sha in dlls.items()}


def binary_record(path: Path, root: Path, owners: dict[str, tuple[str, str]]) -> dict:
    relative = path.relative_to(root).as_posix()
    sha = file_sha256(path)
    expected_sha, owner = owners[relative.casefold()]
    if sha != expected_sha:
        raise AssertionError(f"SHA-256 mismatch for {relative}: got {sha}, expected {expected_sha}")
    return {"path": relative, "sha256": sha, "wheel": owner, "imports": pe_imports(path)}


def _export(library, name: str, restype, *argtypes):
    function = getattr(library, name)
    function.restype = restype
    function.argtypes = argtypes
    return function


def inspect_family(root: Path, family: str, *, candidate: Path | None = None) -> dict:
    folder, expected_owner = FAMILIES[family]
    directory = root / folder
    if family == "pyav" and candidate is not None:
        owners = candidate_owner_index(candidate)
    else:
        owners = wheel_owner_index()
        if family == "qt":
            for dll_name, sha in QT_FFMPEG_DLL_SHA256.items():
                key = f"PySide6/{dll_name}".casefold()
                if key in owners and owners[key][0] != sha:
                    raise AssertionError(f"Pinned Qt FFmpeg digest disagrees with wheel RECORD for {dll_name}")
                owners.setdefault(key, (sha, "PySide6-Addons (pinned)"))

    result = {"directory": folder, "expected_distribution": expected_owner, "components": [], "codecs": {}}
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    module_path = _export(kernel, "GetModuleFileNameW", wintypes.DWORD, wintypes.HMODULE, wintypes.LPWSTR, wintypes.DWORD)
    handle_for = _export(kernel, "GetModuleHandleW", wintypes.HMODULE, wintypes.LPCWSTR)

    with os.add_dll_directory(str(directory)):
        for component in COMPONENTS:
            files = sorted(directory.glob(f"{component}-*.dll"))
            if not files:
                continue
            (path,) = files
            record = binary_record(path, root, owners)
            library = ctypes.CDLL(str(path))
            loaded = ctypes.create_unicode_buffer(32768)
            size = module_path(library._handle, loaded, len(loaded))
            if not 0 < size < len(loaded) or Path(loaded.value).resolve() != path.resolve():
                raise AssertionError(f"Unexpected loader path for {path.name}: {loaded.value}")
            version = _export(library, component + "_version", ctypes.c_uint)()
            record["library_version"] = ".".join(str((version >> shift) & 255) for shift in (16, 8, 0))
            record["license"] = _export(library, component + "_license", ctypes.c_char_p)().decode()
            record["configuration"] = _export(library, component + "_configuration", ctypes.c_char_p)().decode()
            if component == "avutil":
                result["ffmpeg_version"] = _export(library, "av_version_info", ctypes.c_char_p)().decode()
            if component == "avcodec":
                for operation in ("encoder", "decoder"):
                    lookup = _export(library, f"avcodec_find_{operation}_by_name", ctypes.c_void_p, ctypes.c_char_p)
                    result["codecs"][operation] = {name: bool(lookup(name.encode("ascii"))) for name in CODEC_NAMES}
                providers = [name for name in record["imports"] if "x264" in name.casefold() or "x265" in name.casefold()]
                record["loaded_external_codecs"] = []
                for name in providers:
                    mod_size = module_path(handle_for(name), loaded, len(loaded))
                    if not 0 < mod_size < len(loaded):
                        raise AssertionError(f"Cannot resolve loaded external codec {name}")
                    target = Path(loaded.value).resolve()
                    if target != (directory / name).resolve():
                        raise AssertionError(f"External codec loaded outside bundle: {target}")
                    record["loaded_external_codecs"].append(binary_record(target, root, owners))
            result["components"].append(record)

    if family == "qt":
        plugin = directory / "plugins/multimedia/ffmpegmediaplugin.dll"
        result["multimedia_plugin"] = binary_record(plugin, root, owners)
    return result


def evaluate_policy(result: dict, *, strict_lgpl: bool) -> list[str]:
    """Return policy violations across both audited FFmpeg families."""
    problems = []
    for family in ("pyav", "qt"):
        data = result.get(family)
        if not isinstance(data, dict) or not data.get("components"):
            problems.append(f"Missing audited components for {family}")
            continue
        encoders = data.get("codecs", {}).get("encoder", {})
        if strict_lgpl or family == "qt":
            for encoder in FORBIDDEN_ENCODERS:
                if encoders.get(encoder):
                    problems.append(f"Forbidden encoder registered in {family}: {encoder}")
            for comp in data["components"]:
                if comp.get("license") != REQUIRED_LGPL:
                    problems.append(f"Non-LGPLv2.1+ license in {family} {comp.get('path')}: {comp.get('license')}")
                for ext in comp.get("loaded_external_codecs", ()):
                    problems.append(f"Forbidden external codec DLL in {family}: {ext.get('path')}")
                for imp in comp.get("imports", ()):
                    if "x264" in imp.casefold() or "x265" in imp.casefold():
                        problems.append(f"Forbidden external codec import in {family} {comp.get('path')}: {imp}")
    return problems


def run_audit(root: Path, *, candidate: Path | None = None) -> dict:
    windows = Path(os.environ["SYSTEMROOT"])
    env = dict(os.environ, PATH=os.pathsep.join(map(str, (windows / "System32", windows))))
    env["PYTHONPATH"] = str(Path(__file__).resolve().parent)
    result = {}
    for family in FAMILIES:
        cmd = [sys.executable, "-B", __file__, str(root), "--family", family]
        if candidate is not None:
            cmd += ["--codec-candidate", str(candidate)]
        completed = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=30)
        if completed.returncode:
            raise RuntimeError(completed.stderr.strip() or f"Audit failed for {family}")
        result[family] = json.loads(completed.stdout)
    return result


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("internal", type=Path, help="Path to bundled _internal directory")
    parser.add_argument("--codec-candidate", type=Path, help="Staged LGPL PyAV codec candidate directory")
    parser.add_argument("--family", choices=tuple(FAMILIES), help=argparse.SUPPRESS)
    parser.add_argument("--report", type=Path, help="Optional JSON output file")
    args = parser.parse_args(argv)
    root = args.internal.resolve(strict=True)
    candidate = args.codec_candidate.resolve(strict=True) if args.codec_candidate else None
    if args.family:
        print(json.dumps(inspect_family(root, args.family, candidate=candidate)))
        return 0
    result = run_audit(root, candidate=candidate)
    problems = evaluate_policy(result, strict_lgpl=candidate is not None)
    summary = {"codec_audit_valid": not problems, "strict_lgpl": candidate is not None,
               "failures": problems, "families": result}
    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    for family, data in result.items():
        codec = next(item for item in data["components"] if Path(item["path"]).name.startswith("avcodec-"))
        print(f"{family}: {data.get('ffmpeg_version')}, {codec['license']}")
        print(f"  {codec['path']} {codec['sha256']}")
        print(f"  encoders={data['codecs'].get('encoder', {})}")
        print(f"  external_codecs={[item['path'] for item in codec.get('loaded_external_codecs', ())]}")
    print(json.dumps({"codec_audit_valid": summary["codec_audit_valid"],
                      "strict_lgpl": summary["strict_lgpl"], "failures": problems}))
    return int(bool(problems))


if __name__ == "__main__":
    raise SystemExit(main())
