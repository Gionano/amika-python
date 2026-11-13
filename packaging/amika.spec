# Phase-1 directory bundle. Private assets and developer state are never collected.
from pathlib import Path
from PyInstaller.utils.hooks import collect_data_files, collect_dynamic_libs, collect_submodules, copy_metadata

root = Path(SPECPATH).parent
metadata = []
for package in ("PySide6", "live2d-py", "PyOpenGL", "httpx", "av", "packaging"):
    metadata += copy_metadata(package)
# hook-av preserves the Windows wheel's sibling av.libs DLL directory. Copying
# its full distribution metadata also retains the installed PyAV license/authors.
analysis = Analysis(
    [str(root / "packaging/entrypoint.py")],
    pathex=[str(root / "src")],
    binaries=collect_dynamic_libs("live2d"),
    datas=metadata + collect_data_files("live2d", includes=["FrameworkShaders/**/*"]) + [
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
              "PySide6.QtPdf", "PySide6.QtPdfWidgets", "tkinter", "pytest", "ruff", "comtypes",
              "torch", "transformers", "huggingface_hub", "tokenizers", "safetensors", "sentencepiece"],
    noarchive=False,
)
archive = PYZ(analysis.pure)
executable = EXE(archive, analysis.scripts, [], exclude_binaries=True, name="Amika",
                 debug=False, bootloader_ignore_signals=False, strip=False, upx=False,
                 console=True, disable_windowed_traceback=False)
collection = COLLECT(executable, analysis.binaries, analysis.datas, strip=False, upx=False, name="Amika")
