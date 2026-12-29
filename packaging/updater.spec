"""Single-file updater. It runs from staging while Inno replaces the application directory."""

from pathlib import Path
import sys

root = Path(SPECPATH).parent
crypto = Path(sys.base_prefix) / 'DLLs/libcrypto-3-x64.dll'
analysis = Analysis(
    [str(root / 'packaging/updater_entrypoint.py')],
    pathex=[str(root / 'src')],
    binaries=[(str(crypto), '.')],
    datas=[],
    hiddenimports=[],
    hookspath=[],
    runtime_hooks=[],
    excludes=['PySide6', 'numpy', 'av', 'live2d', 'httpx', 'pytest', 'tkinter', 'pip'],
    noarchive=False,
)
pyz = PYZ(analysis.pure)
exe = EXE(pyz, analysis.scripts, analysis.binaries, analysis.datas, [],
          name='AmikaUpdater', debug=False, strip=False, upx=False,
          icon=str(root / 'src/amika/ui/icons/icon.ico'), console=True)
