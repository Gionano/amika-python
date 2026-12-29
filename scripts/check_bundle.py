"""Verify prototype distribution boundaries; not clean-machine release acceptance."""

import argparse
from email.parser import BytesParser
import hashlib
import json
from pathlib import Path, PurePosixPath


BUNDLED_DISTRIBUTIONS = (
    "anyio", "av", "certifi", "h11", "httpcore", "httpx", "idna", "live2d-py",
    "msgpack", "numpy", "packaging", "pillow", "pyopengl", "pyside6", "pyside6-addons",
    "pyside6-essentials", "pyside6-pdf", "shiboken6", "typing-extensions", "websockets",
)
CODEC_NOTICE_FILES = ("COPYING.LGPLv2.1", "LICENSE.md", "winpthreads-COPYING.txt", "BUILD.json")
SOFTWARE_OPENGL_PATH = "amika/software-gl/opengl32.dll"
QT_MESA_SHA256 = "18aedc7a4b610f53bcc7b7a5c5ed9293c7e86f030e3273ad54ed3bb1ebd36702"
STATIC_NOTICE_FILES = (
    ("packaging/notices/OpenSSL-3-Apache-2.0.txt", "notices/OpenSSL",
     "0d542e0c8804e39aa7f37eb00da5a762149dc682d7829451287e11b938e94594"),
    ("packaging/notices/PyOpenGL-3.1.10-LICENSE.txt", "notices/PyOpenGL",
     "d37ec6e00a4f88bf80ec0b7b3b9dbea88534c1c66c2f529dc64c7c02e07a6a1b"),
    ("packaging/notices/Qt-6.12.0-LGPL-3.0-only.txt", "notices/Qt",
     "da7eabb7bafdf7d3ae5e9f223aa5bdc1eece45ac569dc21b3b037520b4464768"),
    ("packaging/notices/Qt-6.12.0-GPL-3.0-only.txt", "notices/Qt",
     "8ceb4b9ee5adedde47b31e975c1d90c73ad27b6b165a1dcd80c7c545eb65b903"),
    ("packaging/notices/FFmpeg-9.0.1-COPYING.LGPLv2.1.txt", "notices/FFmpeg-Qt",
     "246041b6ecf9bc32d718a62c57877c78b5eb397b6467e74ed7ae2626ab189c30"),
    ("packaging/notices/FFmpeg-9.0.1-LICENSE.md", "notices/FFmpeg-Qt",
     "2e1d16c72fd74e12063776371da757322f8b77589386532f4fd8634bde7de1af"),
    ("packaging/notices/zlib-1.3.1-LICENSE.txt", "notices/zlib",
     "845efc77857d485d91fb3e0b884aaa929368c717ae8186b66fe1ed2495753243"),
    ("packaging/notices/Mesa-11.2.2-llvmpipe-LICENSE.txt", "notices/Mesa",
     "ca4eeeb4f8adc83e5cbef7c0cf802b1321f7fce102a9d8f0af7014822085a108"),
    ("packaging/notices/LLVM-3.6.2-LICENSE.TXT", "notices/Mesa",
     "e3bc36440fc927c62d5cc24efeefe225a14d4e34ffeb0c92e430625cce9ee444"),
    ("packaging/notices/CORRESPONDING_SOURCE.md", "notices", None),
)
QT_FFMPEG_DLL_SHA256 = {
    "avcodec-63.dll": "fd6b08a07310d34a6be4349172557f5a234bd66420e28934b625b669a763ba2f",
    "avformat-63.dll": "8a38846c7420f94aa85b4d87dae7d97d5c54a5cdb9eb6c5eb1c7b40a86e2ab8b",
    "avutil-61.dll": "2538cdbed7a6d2c8d1219bf1a79412e6bf657d16ce5759b62df3182813f4e4dc",
    "swresample-7.dll": "a7c667837f334c9d2820ec95c89e7cdf0205698e45341537b3ae6c761d9be1dc",
    "swscale-10.dll": "a6142d95cb96f8397fcc6b99142a674a5f0417206de40091b43a64024b734658",
}


def _notice_problems(internal):
    """Require the installed wheel notices and independently collected licenses."""
    distributions = {
        path.name.removesuffix(".dist-info").rsplit("-", 1)[0].casefold().replace("_", "-"): path
        for path in internal.glob("*.dist-info") if path.is_dir()
    }
    problems = []
    for package in BUNDLED_DISTRIBUTIONS:
        folder = distributions.get(package)
        if folder is None or not (folder / "METADATA").is_file():
            problems.append(f"Missing bundled metadata for {package}")
            continue
        if package == "pyopengl":
            # The wheel omits its main license. Verify the upstream sdist copy below.
            continue
        with (folder / "METADATA").open("rb") as stream:
            notices = BytesParser().parse(stream, headersonly=True).get_all("License-File", [])
        if package == "httpx" and not notices:
            notices = ["LICENSE.md"]
        if not notices:
            problems.append(f"No license files are declared for {package}")
        for name in notices:
            path = PurePosixPath(name)
            if (not path.parts or path.is_absolute() or ".." in path.parts
                    or any(char in name for char in ("\\", ":", "\x00"))
                    or not (folder / "licenses" / path).is_file()):
                problems.append(f"Missing or invalid bundled notice for {package}: {name}")
    for name in ("CPython/LICENSE.txt", "PyInstaller/COPYING.txt"):
        if not (internal / "notices" / name).is_file():
            problems.append(f"Missing bundled notice: {name}")
    source_root = Path(__file__).resolve().parents[1]
    for source, destination, expected_sha256 in STATIC_NOTICE_FILES:
        bundled = internal / destination / Path(source).name
        if not bundled.is_file():
            problems.append(f"Missing bundled notice: {destination}/{Path(source).name}")
            continue
        actual_sha256 = hashlib.sha256(bundled.read_bytes()).hexdigest()
        target_sha256 = expected_sha256
        if target_sha256 is None:
            source_file = source_root / source
            if not source_file.is_file():
                problems.append(f"Missing source notice: {source}")
                continue
            target_sha256 = hashlib.sha256(source_file.read_bytes()).hexdigest()
        if actual_sha256 != target_sha256:
            problems.append(f"Changed bundled notice: {destination}/{Path(source).name}")
    return problems


def _qt_codec_problems(internal):
    """Verify Qt's bundled LGPL FFmpeg 9.0.1 DLLs match pinned hashes."""
    problems = []
    pyside = internal / "PySide6"
    for name, expected_sha256 in QT_FFMPEG_DLL_SHA256.items():
        dll = pyside / name
        if not dll.is_file() or hashlib.sha256(dll.read_bytes()).hexdigest() != expected_sha256:
            problems.append(f"Missing or changed Qt FFmpeg DLL: PySide6/{name}")
    return problems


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
                         ("src/amika/ui/icons/icon.png", "amika/ui/icons/icon.png"),
                         ("src/amika/ui/icons/tray-icon.png", "amika/ui/icons/tray-icon.png"),
                         ("LICENSE", "LICENSE"),
                         ("THIRD_PARTY_NOTICES.md", "THIRD_PARTY_NOTICES.md")):
        resource = bundle / "_internal" / destination
        if (not resource.is_file() or hashlib.sha256(resource.read_bytes()).digest()
                != hashlib.sha256((source_root / source).read_bytes()).digest()):
            problems.append(f"Bundled resource is missing or changed: {destination}")
    # Cubism resolves these third-party resources relative to its package.
    # Collecting only the .pyd yields an initialized model but no rendered frames.
    shaders = bundle / "_internal" / "live2d" / "FrameworkShaders"
    for name in ("VertShaderSrc.vert", "FragShaderSrc.frag", "FragShaderSrcSetupMask.frag"):
        if not (shaders / name).is_file():
            problems.append(f"Required Cubism shader is missing: {name}")
    internal = bundle / "_internal"
    for name in ("PySide6/opengl32sw.dll", SOFTWARE_OPENGL_PATH):
        library = internal / name
        if not library.is_file():
            problems.append(f"Missing software OpenGL library: {name}")
        else:
            with library.open("rb") as stream:
                if hashlib.file_digest(stream, "sha256").hexdigest() != QT_MESA_SHA256:
                    problems.append(f"Changed software OpenGL library: {name}")
    forbidden_names = {"settings.json", "secrets.dat", "setup-progress.json", "characterCard.json", ".env"}
    for path in bundle.rglob("*"):
        if not path.is_file():
            continue
        if path.name.casefold() == "opengl32.dll" and path != internal / SOFTWARE_OPENGL_PATH:
            problems.append(f"Unexpected OpenGL override: {path.relative_to(bundle).as_posix()}")
        if path.name in forbidden_names or path.suffix.lower() in {
                ".moc3", ".js", ".cjs", ".mjs", ".safetensors", ".gguf", ".ckpt"}:
            problems.append(f"Forbidden distribution file: {path.relative_to(bundle).as_posix()}")
        if path.name.lower() in {"node.exe", "electron.exe", "sd-cli.exe", "7zr.exe", "7zz.exe",
                                 "python.exe"} or "qtwebengine" in path.name.lower():
            problems.append(f"Unneeded runtime: {path.relative_to(bundle).as_posix()}")
    return (problems + _notice_problems(bundle / "_internal")
            + _qt_codec_problems(bundle / "_internal") + _qt_icu_compatibility(bundle))


def _codec_candidate_problems(bundle, candidate):
    """Verify that the frozen bundle selected the explicitly staged codec build."""
    internal = bundle / "_internal"
    site = candidate / "site"
    libraries = {path.name: path for path in (site / "av.libs").glob("*.dll") if path.is_file()}
    expected = {"avcodec-62", "avdevice-62", "avfilter-11", "avformat-62", "avutil-60",
                "swresample-6", "swscale-9", "libwinpthread-1"}
    names = {name.removesuffix(".dll").rsplit("-", 1)[0] for name in libraries}
    if len(libraries) != len(expected) or names != expected:
        return ["Codec candidate must stage the seven FFmpeg 8 libraries and winpthreads"]
    installed = {path.name for path in (internal / "av.libs").glob("*.dll") if path.is_file()}
    problems = [] if installed == set(libraries) else ["Bundled PyAV library set differs from the candidate"]
    files = [(path, Path("av.libs") / name) for name, path in libraries.items()]
    extensions = list((site / "av").rglob("*.pyd"))
    if not extensions:
        problems.append("Codec candidate has no PyAV extensions")
    try:
        report = json.loads((candidate / "notices/BUILD.json").read_text(encoding="utf-8"))
        if (report["dll_sha256"] != {key: hashlib.sha256(path.read_bytes()).hexdigest()
                                    for key, path in libraries.items()}
                or report["extension_sha256"] != {path.relative_to(site).as_posix():
                    hashlib.sha256(path.read_bytes()).hexdigest() for path in extensions}):
            problems.append("Staged codec binaries differ from the build report")
    except (OSError, ValueError, KeyError, TypeError):
        problems.append("Cannot read codec build report")
    files.extend((path, path.relative_to(site)) for path in extensions)
    files.extend((candidate / "notices" / name, Path("notices/FFmpeg-PyAV") / name)
                 for name in CODEC_NOTICE_FILES)
    for source, relative in files:
        installed_path = internal / relative
        if (not source.is_file() or not installed_path.is_file()
                or hashlib.sha256(source.read_bytes()).digest()
                != hashlib.sha256(installed_path.read_bytes()).digest()):
            problems.append(f"Bundled codec file is missing or differs from the candidate: {relative.as_posix()}")
    for path in internal.rglob("*.dll"):
        if "x264" in path.name.casefold() or "x265" in path.name.casefold():
            problems.append(f"Unexpected external encoder: {path.relative_to(internal).as_posix()}")
    return problems


def _release_gate_problems(bundle, *, has_codec_candidate):
    """Enforce release manifest approval, pinned asset hashes, and LGPL codec candidate."""
    problems = []
    if not has_codec_candidate:
        problems.append("Release builds require --codec-candidate with the LGPL PyAV build")
    internal = bundle / "_internal"
    manifest_path = internal / "assets/manifest.json"
    if not manifest_path.is_file():
        return problems + ["Missing bundled asset manifest: assets/manifest.json"]
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return problems + ["Cannot parse bundled asset manifest: assets/manifest.json"]
    if not isinstance(manifest, dict) or manifest.get("releaseApproved") is not True:
        problems.append("Release asset manifest is not approved (releaseApproved must be true)")
        return problems
    default_avatar = manifest.get("defaultAvatar")
    assets = manifest.get("assets")
    if not isinstance(default_avatar, str) or not default_avatar.strip():
        problems.append("Approved release manifest must declare defaultAvatar")
    if not isinstance(assets, list) or not assets:
        problems.append("Approved release manifest must list pinned release assets")
        return problems
    assets_root = (internal / "assets").resolve()
    for entry in assets:
        rel = entry.get("path") if isinstance(entry, dict) else None
        expected_sha = entry.get("sha256") if isinstance(entry, dict) else None
        if (not isinstance(rel, str) or not rel or not isinstance(expected_sha, str)
                or len(expected_sha) != 64):
            problems.append("Invalid asset entry in release manifest")
            continue
        target = (assets_root / rel).resolve()
        if (not target.is_relative_to(assets_root) or not target.is_file()
                or hashlib.sha256(target.read_bytes()).hexdigest() != expected_sha.lower()):
            problems.append(f"Missing or changed approved release asset: {rel}")
    return problems


def frozen_source_problems(pyz, executable):
    """Verify both programs against their build tree, including the application version."""
    root = Path(__file__).resolve().parents[1] / 'src'
    problems = []
    for name in sorted(pyz.toc):
        if name != 'amika' and not name.startswith('amika.'):
            continue
        components = name.split('.')
        if not all(part.isidentifier() for part in components):
            problems.append(f'{executable} has an invalid module name')
            continue
        path = root.joinpath(*components)
        path = path / '__init__.py' if path.is_dir() else path.with_suffix('.py')
        code = pyz.extract(name)
        if (not path.is_file() or not hasattr(code, 'co_filename')
                or compile(path.read_bytes(), code.co_filename, 'exec', dont_inherit=True) != code):
            problems.append(f'{executable} differs from source: {name}')
    return problems


def updater_problems(bundle, *, release=False):
    """Inspect the actual embedded digest without executing the frozen app."""
    import marshal
    import sys
    from PyInstaller.archive.readers import CArchiveReader
    helper = bundle / "AmikaUpdater.exe"
    if not helper.is_file() or not (bundle / "_internal/libcrypto-3-x64.dll").is_file():
        return ["Missing independent updater or OpenSSL 3"]
    problems = []
    try:
        outer = CArchiveReader(str(bundle / "Amika.exe"))
        hook = marshal.loads(outer.extract("amika_updater_pin"))
        if hashlib.sha256(helper.read_bytes()).hexdigest() not in hook.co_consts:
            problems.append("Updater executable differs from embedded pin")
        for path in (helper, bundle / "Amika.exe"):
            archive = CArchiveReader(str(path))
            pyz = archive.open_embedded_archive(next(k for k, v in archive.toc.items() if v[-1] == 'z'))
            required = {"amika", "amika.updates.signature", "amika.updates.manifest",
                        "amika.updates.verify", "amika.updates.helper"}
            if path != helper:
                required.update({"amika.updates.service", "amika.updates.launcher",
                                 "amika.ui.update_controller", "amika.ui.update_controls"})
            if not required.issubset(pyz.toc) or any(
                    name.endswith("update_signing") for name in pyz.toc):
                problems.append("Invalid update verification or signing boundary")
            problems.extend(frozen_source_problems(pyz, path.name))
            if path == helper and not any(name.lower() == "libcrypto-3-x64.dll" for name in archive.toc):
                problems.append("Standalone updater lacks OpenSSL")
    except (OSError, ValueError, KeyError, StopIteration, TypeError, EOFError):
        problems.append("Cannot verify frozen updater pin")
    if release:
        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
        from amika.updates.manifest import PUBLIC_KEYS
        from amika.updates.verify import STABLE_PUBLISHER
        if len(PUBLIC_KEYS["stable"]) != 32 or len(STABLE_PUBLISHER) != 32:
            problems.append("Stable release requires approved Ed25519 and Authenticode publisher pins")
    return problems


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bundle", type=Path)
    parser.add_argument("--codec-candidate", type=Path)
    parser.add_argument("--release", action="store_true",
                        help="Enforce releaseApproved asset manifest and LGPL codec candidate")
    args = parser.parse_args()
    failures = audit(args.bundle) + updater_problems(args.bundle, release=args.release)
    if args.codec_candidate is not None:
        failures += _codec_candidate_problems(args.bundle, args.codec_candidate)
    if args.release:
        failures += _release_gate_problems(args.bundle, has_codec_candidate=args.codec_candidate is not None)
    print(json.dumps({
        "prototype_bundle_valid": not failures,
        "release_gate_passed": bool(args.release and not failures),
        "failures": failures,
        "release_accepted": False,
    }))
    return bool(failures)


if __name__ == "__main__":
    raise SystemExit(main())
