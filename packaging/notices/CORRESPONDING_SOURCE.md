# Corresponding Source and Dynamic Relinking Information

This document records the exact upstream source revisions, archive digests,
build configurations, and dynamic-relinking boundaries for the LGPL and
associated third-party libraries bundled in the Windows x64 Amika distribution.

All Amika-authored application code is MIT licensed. Third-party binaries retain
their respective licenses, included verbatim under `_internal/notices/` and the
`*.dist-info/licenses/` directories.

## 1. Qt 6.12.0, PySide6 6.12.0, and Shiboken6 6.12.0 (LGPL-3.0-only)

- **Bundled packages:** `PySide6` 6.12.0, `PySide6-Addons` 6.12.0,
  `PySide6-Essentials` 6.12.0, `PySide6-Pdf` 6.12.0.140, `shiboken6` 6.12.0
  (official Windows x64 PyPI wheels, unmodified).
- **Selected open-source license:** GNU Lesser General Public License v3.0
  (`notices/Qt/Qt-6.12.0-LGPL-3.0-only.txt`), accompanied by GNU General Public
  License v3.0 (`notices/Qt/Qt-6.12.0-GPL-3.0-only.txt`).
- **Upstream sources:**
  - Qt supermodule commit (`v6.12.0` provisioning reference):
    `https://github.com/qt/qt5/tree/ef25002ed292b132d1ed3246bfcee1d24a9cd966`
  - Qt for Python (`pyside-setup`):
    `https://code.qt.io/cgit/pyside/pyside-setup.git/` (tag `v6.12.0`)
  - Official Qt source archives:
    `https://download.qt.io/official_releases/qt/6.12/6.12.0/`
- **Dynamic relinking:** Qt, PySide6, and Shiboken6 are shipped as unmodified
  shared libraries (`.dll` and `.pyd`) under `_internal/PySide6/` and
  `_internal/shiboken6/`. Users may replace compatible ABI builds of these
  shared libraries directly in those directories without relinking `Amika.exe`.

## 2. Qt-Bundled FFmpeg 9.0.1 (LGPL-2.1-or-later) and zlib 1.3.1 (Zlib)

Qt Multimedia (`PySide6-Addons` 6.12.0) ships five FFmpeg 9.0.1 shared libraries
under `_internal/PySide6/`, compiled against stock FFmpeg 9.0.1 and statically
linked with zlib 1.3.1. No external GPL encoders (`x264`, `x265`) are enabled.

- **Bundled notices:**
  - `notices/FFmpeg-Qt/FFmpeg-9.0.1-COPYING.LGPLv2.1.txt`
  - `notices/FFmpeg-Qt/FFmpeg-9.0.1-LICENSE.md`
  - `notices/zlib/zlib-1.3.1-LICENSE.txt`
- **FFmpeg 9.0.1 corresponding source:**
  - Release archive: `https://ffmpeg.org/releases/ffmpeg-9.0.1.tar.gz`
    (SHA-1 `89c318905212e6b67e10e42ab10ab8007e0aefda`)
  - Git commit (`n9.0.1`):
    `https://github.com/FFmpeg/FFmpeg/tree/bf1b838f2ab88b4f8fd83443325c782ea0e0f7fa`
  - Qt 6.12.0 Windows provisioning recipe:
    `https://github.com/qt/qt5/blob/ef25002ed292b132d1ed3246bfcee1d24a9cd966/coin/provisioning/common/windows/install-ffmpeg.ps1`
  - Configure flags exported by the bundled DLLs:
    `--disable-programs --disable-doc --disable-debug --enable-network --disable-lzma --enable-pic --disable-vulkan --disable-v4l2-m2m --disable-decoder=truemotion1 --disable-avdevice --disable-avfilter --enable-zlib --extra-cflags='-IC:/zlib-1.3.1/build/amd64' --extra-ldflags='-LIBPATH:C:/zlib-1.3.1/build/amd64' --toolchain=msvc --enable-shared --disable-static`
- **zlib 1.3.1 corresponding source (statically linked into Qt FFmpeg DLLs):**
  - Release archive: `https://github.com/madler/zlib/releases/download/v1.3.1/zlib-1.3.1.tar.gz`
    - SHA-1: `f535367b1a11e2f9ac3bec723fb007fbc0d189e5`
    - SHA-256: `9a93b2b7dfdac77ceba5a558a580e74667dd6fede4585b91eefb60f03b72df23`
  - Qt 6.12.0 Windows build script (patches out `-base:0x...` in `win32/Makefile.msc`
    and `#include <unistd.h>` in `zconf.h`, then builds via `nmake /f win32\Makefile.msc`):
    `https://github.com/qt/qt5/blob/ef25002ed292b132d1ed3246bfcee1d24a9cd966/coin/provisioning/common/windows/zlib.ps1`
- **Pinned Qt FFmpeg DLL SHA-256 digests (`_internal/PySide6/`):**
  - `avcodec-63.dll` (63.1.101): `fd6b08a07310d34a6be4349172557f5a234bd66420e28934b625b669a763ba2f`
  - `avformat-63.dll` (63.1.101): `8a38846c7420f94aa85b4d87dae7d97d5c54a5cdb9eb6c5eb1c7b40a86e2ab8b`
  - `avutil-61.dll` (61.1.101): `2538cdbed7a6d2c8d1219bf1a79412e6bf657d16ce5759b62df3182813f4e4dc`
  - `swresample-7.dll` (7.1.101): `a7c667837f334c9d2820ec95c89e7cdf0205698e45341537b3ae6c761d9be1dc`
  - `swscale-10.dll` (10.1.101): `a6142d95cb96f8397fcc6b99142a674a5f0417206de40091b43a64024b734658`
- **Dynamic relinking:** These five libraries are dynamically loaded by Qt
  Multimedia and may be replaced with ABI-compatible FFmpeg 9.0.1 shared
  libraries inside `_internal/PySide6/`.

## 3. PyAV 16.1.0 (BSD-3-Clause), FFmpeg 8.0.1 (LGPL-2.1-or-later), and winpthreads

When built with the LGPL codec candidate (`scripts/build_prototype.ps1 -CodecCandidate`),
PyAV 16.1.0 is compiled against stock FFmpeg 8.0.1 shared libraries with all
encoders and external GPL codecs (`x264`, `x265`) disabled.

- **Bundled notices (`_internal/notices/FFmpeg-PyAV/`):**
  - `COPYING.LGPLv2.1`
  - `LICENSE.md`
  - `winpthreads-COPYING.txt`
  - `BUILD.json` (records exact DLL/extension SHA-256 digests and configure strings)
- **Corresponding sources:**
  - PyAV 16.1.0 commit `bae50fa636afc1e5fd4ede2961c824aaa9a5a81d`:
    `https://codeload.github.com/PyAV-Org/PyAV/zip/bae50fa636afc1e5fd4ede2961c824aaa9a5a81d`
    (SHA-256 `0bc42172231c4221975557b48b52c8c9cd6cbaa2d5eaa47b0acc4c73e33cf621`)
  - FFmpeg 8.0.1 commit `894da5ca7d742e4429ffb2af534fcda0103ef593`:
    `https://codeload.github.com/FFmpeg/FFmpeg/tar.gz/894da5ca7d742e4429ffb2af534fcda0103ef593`
    (SHA-256 `9dad3557314f1b7923b61aff15e30079e964c3b41276bbd43dd8bb15b8028b5f`)
  - MSYS2 UCRT64 winpthreads `14.0.0.r426.g4564ee4b5-1` (commit `4564ee4b5063097bf747af3a3f8270a28adff820`):
    `https://github.com/mingw-w64/mingw-w64/tree/4564ee4b5063097bf747af3a3f8270a28adff820/mingw-w64-libraries/winpthreads`
  - Repaired wheel (`av-16.1.0-cp311-cp311-win_amd64.whl`) SHA-256:
    `8e5e422da1179b97adf7b2bd47b74bef0060b49aa7259ae676cec758bfc9d7be`
- **Configure flags & rebuild recipe:** Recorded verbatim in
  `docs/release-codecs.md` and `_internal/notices/FFmpeg-PyAV/BUILD.json`.
- **Dynamic relinking:** FFmpeg 8.0.1 shared libraries and `libwinpthread-1` are
  dynamically loaded from `_internal/av.libs/` and may be replaced with
  ABI-compatible builds.

## 4. Mesa llvmpipe 11.2.2 and LLVM 3.6.2

PySide6-Essentials 6.12.0 supplies `_internal/PySide6/opengl32sw.dll` on Windows x64.
The avatar worker loads a byte-identical copy from `_internal/amika/software-gl/opengl32.dll`
when using CPU rendering. Both copies have SHA-256
`18aedc7a4b610f53bcc7b7a5c5ed9293c7e86f030e3273ad54ed3bb1ebd36702`.
All PE sections match Qt’s archived x64 Mesa 11.2.2 build.
[Qt Windows binaries](https://download.qt.io/development_releases/prebuilt/llvmpipe/windows/)

The Mesa notice is `_internal/notices/Mesa/Mesa-11.2.2-llvmpipe-LICENSE.txt`.
It reproduces Qt’s MIT notices for Brian Paul and the Khronos Group and the Boost Software License 1.0
notice for the C11 threads emulation library. The Mesa 11.2.2 source archive has SHA-256
`40e148812388ec7c6d7b6657d5a16e2e8dabba8b97ddfceea5197947647bdfb4`.
[Qt Mesa attribution](https://doc.qt.io/qt-6/qt-attribution-llvmpipe.html) · [Mesa source archive](https://archive.mesa3d.org/older-versions/11.x/11.2.2/mesa-11.2.2.tar.xz)

The driver identifies its compiler as LLVM 3.6.2. Its University of Illinois/NCSA
license is included as `_internal/notices/Mesa/LLVM-3.6.2-LICENSE.TXT`.
[LLVM source archive](https://releases.llvm.org/3.6.2/llvm-3.6.2.src.tar.xz) · [LLVM license](https://github.com/llvm/llvm-project/blob/llvmorg-3.6.2/llvm/LICENSE.TXT)
