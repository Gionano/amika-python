# Phase-1 directory bundle. Private assets and developer state are never collected.
from pathlib import Path
from runpy import run_path
import os
import sys
from PyInstaller.utils.hooks import collect_data_files, collect_dynamic_libs, collect_submodules, copy_metadata

root = Path(SPECPATH).parent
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
    [str(root / "packaging/entrypoint.py")],
    pathex=[str(root / "src")],
    binaries=collect_dynamic_libs("live2d"),
    datas=metadata + notices + collect_data_files("live2d", includes=["FrameworkShaders/**/*"]) + [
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
    hookspath=[], hooksconfig={}, runtime_hooks=[],
    excludes=["PySide6.QtWebEngineCore", "PySide6.QtWebEngineWidgets", "PySide6.QtWebChannel",
              "PySide6.QtPdf", "PySide6.QtPdfWidgets", "tkinter", "pytest", "_pytest",
              "pygments", "ruff", "comtypes",
              "torch", "transformers", "huggingface_hub", "tokenizers", "safetensors", "sentencepiece"],
    noarchive=False,
)
archive = PYZ(analysis.pure)
executable = EXE(archive, analysis.scripts, [], exclude_binaries=True, name="Amika",
                 debug=False, bootloader_ignore_signals=False, strip=False, upx=False,
                 console=True, disable_windowed_traceback=False)
collection = COLLECT(executable, analysis.binaries, analysis.datas, strip=False, upx=False, name="Amika")
