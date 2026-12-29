# Phase-1 directory bundle. Private assets and developer state are never collected.
import hashlib
from pathlib import Path
import shutil
from runpy import run_path
import os
import sys
from PyInstaller.utils.hooks import collect_data_files, collect_dynamic_libs, collect_submodules, copy_metadata, get_package_paths

root = Path(SPECPATH).parent
helper = Path(DISTPATH) / "AmikaUpdater.exe"
if not helper.is_file():
    raise SystemExit("Build packaging/updater.spec first using the same distpath.")
pin = hashlib.sha256(helper.read_bytes()).hexdigest()
pin_hook = Path(workpath) / "amika_updater_pin.py"
pin_hook.write_text(f"import sys\nsys._amika_updater_sha256 = {pin!r}\n", encoding="ascii")
entrypoint = "release_entrypoint.py" if "--release" in sys.argv[1:] else "entrypoint.py"
icons = root / "src/amika/ui/icons"
bundle_check = run_path(str(root / "scripts/check_bundle.py"))
notice_packages = bundle_check["BUNDLED_DISTRIBUTIONS"]
metadata = []
for package in notice_packages:
    metadata += copy_metadata(package)
pyinstaller_metadata = Path(copy_metadata("pyinstaller")[0][0])
notices = [
    (str(Path(sys.base_prefix) / "LICENSE.txt"), "notices/CPython"),
    (str(pyinstaller_metadata / "licenses/COPYING.txt"), "notices/PyInstaller"),
] + [(str(root / src), dst) for src, dst, _ in bundle_check["STATIC_NOTICE_FILES"]]
codec_notices = os.environ.get("AMIKA_PYAV_NOTICES")
if codec_notices:
    notices += [(str(Path(codec_notices) / name), "notices/FFmpeg-PyAV") for name in
                bundle_check["CODEC_NOTICE_FILES"]]
# hook-av preserves the Windows wheel's sibling av.libs DLL directory. Copying
# its full distribution metadata also retains the installed PyAV license/authors.
analysis = Analysis(
    [str(root / "packaging" / entrypoint)],
    pathex=[str(root / "src")],
    binaries=collect_dynamic_libs("live2d"),
    datas=metadata + notices + collect_data_files("live2d", includes=["FrameworkShaders/**/*"]) + [
                      (str(icons / "icon.png"), "amika/ui/icons"),
                      (str(icons / "tray-icon.png"), "amika/ui/icons"),
                      (str(root / "assets/manifest.json"), "assets"),
                      (str(root / "assets/managed-engines.json"), "assets"),
                      (str(root / "src/amika/memory/embedding/service.py"), "assets/managed-runtime"),
                      (str(root / "src/amika/setup/engine_verify.py"), "assets/managed-runtime"),
                      (str(root / "LICENSE"), "."), (str(root / "THIRD_PARTY_NOTICES.md"), ".")],
    hiddenimports=collect_submodules("live2d") + ["amika.audio.dmo", "amika.audio.qt_playback",
                                                 "amika.audio.wasapi", "amika.audio.wasapi_player",
                                                 "amika.avatar.playback_motion",
                                                 "amika.setup.engine_environment",
                                                 "amika.setup.engine_bootstrap",
                                                 "amika.setup.engine_resources"],
    hookspath=[], hooksconfig={}, runtime_hooks=[str(pin_hook)],
    excludes=["PySide6.QtWebEngineCore", "PySide6.QtWebEngineWidgets", "PySide6.QtWebChannel",
              "PySide6.QtPdf", "PySide6.QtPdfWidgets", "tkinter", "pytest", "_pytest",
              "pygments", "ruff", "comtypes",
              "torch", "transformers", "huggingface_hub", "tokenizers", "safetensors", "sentencepiece"],
    noarchive=False,
)
archive = PYZ(analysis.pure)
executable = EXE(archive, analysis.scripts, [], exclude_binaries=True, name="Amika",
                 debug=False, bootloader_ignore_signals=False, strip=False, upx=False,
                 icon=str(icons / "icon.ico"), console=False, disable_windowed_traceback=True)
# Cubism imports opengl32.dll by name. Only the isolated CPU worker explicitly loads
# this private copy of Qt's Mesa library. The ordinary Windows DLL search stays intact.
mesa = Path(get_package_paths("PySide6")[1]) / "opengl32sw.dll"
software_gl = [(bundle_check["SOFTWARE_OPENGL_PATH"], str(mesa), "BINARY")]
collection = COLLECT(executable, analysis.binaries, analysis.datas, software_gl,
                     strip=False, upx=False, name="Amika")
shutil.copyfile(helper, Path(DISTPATH) / "Amika/AmikaUpdater.exe")
