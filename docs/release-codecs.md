# FFmpeg builds in the Windows prototype

The November 29 prototype ships two FFmpeg builds. The audit loaded each family
in a separate process with Windows-only PATH and checked the DLL paths returned
by the loader. All twelve FFmpeg DLLs, both external codec DLLs and the Qt
multimedia plug-in matched the installed wheel RECORD digests. Exact paths,
configuration strings, imports and SHA-256 values are in
`.local/release-codecs-20261129/codec-report.json`.

| Wheel | FFmpeg | avcodec | Exported license | Registered x264/x265 encoders |
| --- | --- | --- | --- | --- |
| PyAV 16.1.0 | 8.0.1 | 62.11.100 | LGPL version 3 or later | `libx264`, `libx264rgb`, `libx265` |
| PySide6 Addons 6.12.0 | 9.0.1 | 63.1.101 | LGPL version 2.1 or later | None |

## PyAV source and configuration

The packaged `avcodec-62` imports and loads both hashed x264 and x265 DLLs.
The PyAV release manifest selects FFmpeg dependency build `8.0.1-3`.
Its Windows CI recipe builds that dependency with `--enable-version3`,
`--enable-libx264` and `--enable-libx265`. Its `ffmpeg.patch` moves both codecs
from the GPL dependency list to the version-3 dependency list. That change
explains the missing `--enable-gpl` flag and the LGPLv3 string on the audited
DLL. The external codecs retain their own license terms. The recipe identifies
x264 revision `32c3b801191522961102d4bea292cdb61068d0dd` and x265 4.1.
[PyAV dependency manifest](https://github.com/PyAV-Org/PyAV/blob/bae50fa636afc1e5fd4ede2961c824aaa9a5a81d/scripts/ffmpeg-8.0.json) ·
[FFmpeg patch](https://github.com/PyAV-Org/pyav-ffmpeg/blob/9e63121cf6ef9bc1744956c7a4cb772589c80806/patches/ffmpeg.patch) ·
[Windows CI recipe](https://github.com/PyAV-Org/pyav-ffmpeg/blob/9e63121cf6ef9bc1744956c7a4cb772589c80806/.github/workflows/build-ffmpeg.yml) ·
[Upstream FFmpeg configure](https://github.com/FFmpeg/FFmpeg/blob/n8.0.1/configure#L1880-L1894)

## Windows PyAV codec candidate

Amika uses PyAV for MP3, WAV and Ogg Opus decoding and resampling, plus NV12
conversion for Windows cameras. The replacement uses stock FFmpeg 8.0.1 shared
libraries, native audio decoders, and the resampling and pixel conversion
libraries. It builds with the upstream license checks, no external codecs, and
encoding disabled. The development environment can still use the PyPI wheel.

| Build input | SHA-256 |
| --- | --- |
| [FFmpeg 8.0.1 commit archive](https://codeload.github.com/FFmpeg/FFmpeg/tar.gz/894da5ca7d742e4429ffb2af534fcda0103ef593) | `9dad3557314f1b7923b61aff15e30079e964c3b41276bbd43dd8bb15b8028b5f` |
| [PyAV 16.1.0 commit archive](https://codeload.github.com/PyAV-Org/PyAV/zip/bae50fa636afc1e5fd4ede2961c824aaa9a5a81d) | `0bc42172231c4221975557b48b52c8c9cd6cbaa2d5eaa47b0acc4c73e33cf621` |
| [MSYS2 Make 4.4.1-3](https://repo.msys2.org/msys/x86_64/make-4.4.1-3-x86_64.pkg.tar.zst) | `af0bdba17f06fe037f0194069adaa31a8fe45f1a11381501896aea1fae37bd5d` |
| [MSYS2 NASM 3.02-1](https://repo.msys2.org/msys/x86_64/nasm-3.02-1-x86_64.pkg.tar.zst) | `1ab3d9d7f86f57a66cc506799648527b9215c3eb1b7bd404d886d59b503a05b7` |

Extract the hash-verified archives into a repository `.local` directory. The
build uses MSYS2 UCRT64 GCC 16.2.0, Make and NASM. Run from the extracted FFmpeg
source directory in MSYS2 Bash, with Make and NASM ahead of `/ucrt64/bin` and
`/usr/bin` on `PATH`. The adjacent `tmp` directory holds configure's probes.

```bash
mkdir -p ../tmp
export TMPDIR=../tmp
./configure --prefix=/ --target-os=mingw32 --arch=x86_64 \
  --disable-programs --disable-doc --disable-autodetect --disable-network \
  --enable-shared --disable-static --disable-gpl --disable-nonfree \
  --disable-libx264 --disable-libx265 --disable-muxers --disable-encoders \
  --disable-filters --enable-filter=abuffer,abuffersink,aformat,aresample,anull,loudnorm \
  --disable-indevs --disable-outdevs --disable-demuxers --enable-demuxer=mp3,wav,ogg \
  --extra-ldflags=-static-libgcc
make -j10
make DESTDIR=../ffmpeg-stage install
```

Use the repository CPython 3.11 x64 environment and put UCRT64 GCC first on
`PATH`. Install Cython `3.2.4`, wheel `0.45.1`, and delvewheel `1.12.0` into a
separate `wheel-tools` directory with `uv pip install --target`; set
`PYTHONPATH` to that directory in the build shell. Run the following from the
extracted PyAV source directory with `$python` pointing to the repository
interpreter and `$work` pointing to the directory containing both sources.
Define `MS_WIN64` explicitly for the MSVC-built CPython headers when compiling
with 64-bit GCC. The candidate also carries the UCRT64 winpthreads DLL from
MSYS2 package `14.0.0.r426.g4564ee4b5-1`; staging requires its matching notice.
[Winpthreads source](https://github.com/mingw-w64/mingw-w64/tree/4564ee4b5063097bf747af3a3f8270a28adff820/mingw-w64-libraries/winpthreads)

```powershell
& $python -B setup.py "--ffmpeg-dir=$work/ffmpeg-stage" build_ext --compiler=mingw32 --define=MS_WIN64 --parallel=8 bdist_wheel --dist-dir "$work/wheel-raw"
$wheel = 'av-16.1.0-cp311-cp311-win_amd64.whl'
& $python -B -m delvewheel repair --add-path "$work/ffmpeg-stage/bin" --wheel-dir "$work/wheel-repaired" "$work/wheel-raw/$wheel"
```

From the repository root, stage the repaired wheel and build a separate
prototype. The staging script checks the imported native library versions,
license, configuration, and required decoders in an isolated process. It
copies the FFmpeg notices and writes the wheel and DLL hashes. The bundle
audit compares PyAV binaries and notices against the staged files and the
recorded build hashes. The output is under `.local/codec-candidate-bundle/dist`.

```powershell
$candidate = "$work/candidate"
& $python -B scripts/stage_codec_candidate.py "$work/wheel-repaired/$wheel" `
  "$work/ffmpeg-894da5ca7d742e4429ffb2af534fcda0103ef593.tar.gz" $candidate `
  --winpthread-license 'C:/msys64/ucrt64/share/licenses/libwinpthread/COPYING'
./scripts/build_prototype.ps1 -CodecCandidate $candidate
```

Publishing will require making corresponding source and applicable notices
available with the release. [FFmpeg's distribution checklist](https://ffmpeg.org/legal.html)

## Qt source, notices, and corresponding source

Qt's separate build reports LGPLv2.1+, enables shared libraries and zlib, and
exposes neither external encoder. Its avcodec uses ABI 63, while the PyAV wheel
uses ABI 62. Qt's tagged FFmpeg version and the wheel's binary hashes are
identified and enforced by `scripts/check_bundle.py`:

- **Qt 6.12.0 / PySide6 / Shiboken6 (LGPL-3.0-only):** Verbatim `LGPL-3.0-only.txt`
  and `GPL-3.0-only.txt` from `qt/qt5` commit
  `ef25002ed292b132d1ed3246bfcee1d24a9cd966` are bundled under
  `_internal/notices/Qt/`.
- **Qt FFmpeg 9.0.1 (LGPL-2.1-or-later):** The Qt 6.12.0 Windows provisioning
  script at commit `ef25002ed292b132d1ed3246bfcee1d24a9cd966` specifies stock
  `ffmpeg-9.0.1.tar.gz` (SHA-1 `89c318905212e6b67e10e42ab10ab8007e0aefda`,
  tag `n9.0.1` commit `bf1b838f2ab88b4f8fd83443325c782ea0e0f7fa`). Its MSVC
  flags match those exported by the five audited `PySide6/*.dll` binaries.
  Verbatim `COPYING.LGPLv2.1` and `LICENSE.md` from commit
  `bf1b838f2ab88b4f8fd83443325c782ea0e0f7fa` are bundled under
  `_internal/notices/FFmpeg-Qt/`, and all five DLL SHA-256 digests are checked
  by `scripts/check_bundle.py`.
- **zlib 1.3.1 (Zlib License, statically linked into Qt FFmpeg):** Qt's
  `coin/provisioning/common/windows/zlib.ps1` at the same commit specifies
  `zlib-1.3.1.tar.gz` (SHA-1 `f535367b1a11e2f9ac3bec723fb007fbc0d189e5`,
  SHA-256 `9a93b2b7dfdac77ceba5a558a580e74667dd6fede4585b91eefb60f03b72df23`),
  patching out `-base:0x...` in `win32/Makefile.msc` and `#include <unistd.h>`
  in `zconf.h`. Its verbatim `LICENSE` extracted from the verified archive is
  bundled under `_internal/notices/zlib/`.
- **Corresponding-source manifest:** `packaging/notices/CORRESPONDING_SOURCE.md`
  is bundled at `_internal/notices/CORRESPONDING_SOURCE.md` and records upstream
  source URLs, commits, archive digests, configure flags, and dynamic-relinking
  paths for Qt 6.12.0, Qt FFmpeg 9.0.1, zlib 1.3.1, and the LGPL PyAV 16.1.0 /
  FFmpeg 8.0.1 candidate.

[Qt FFmpeg provisioning](https://github.com/qt/qt5/blob/ef25002ed292b132d1ed3246bfcee1d24a9cd966/coin/provisioning/common/windows/install-ffmpeg.ps1) ·
[Qt zlib provisioning](https://github.com/qt/qt5/blob/ef25002ed292b132d1ed3246bfcee1d24a9cd966/coin/provisioning/common/windows/zlib.ps1) ·
[Qt FFmpeg attribution](https://doc.qt.io/qt-6/qtmultimedia-attribution-ffmpeg.html) ·
[FFmpeg n9.0.1 source](https://github.com/FFmpeg/FFmpeg/tree/bf1b838f2ab88b4f8fd83443325c782ea0e0f7fa) ·
[zlib 1.3.1 archive](https://github.com/madler/zlib/releases/download/v1.3.1/zlib-1.3.1.tar.gz)

To build both the LGPL codec-candidate directory bundle and prototype installer:

```powershell
./scripts/build_prototype.ps1 -CodecCandidate .local/codec-replacement-20261129/candidate -Installer -IsccPath .local/installer-validation-20261128/compiler/ISCC.exe
```

From this workspace, rerun the live binary audit with the pinned development Python:

```powershell
.\.venv\Scripts\python.exe -B scripts/audit_codecs.py .local/codec-candidate-bundle/dist/Amika/_internal --codec-candidate .local/codec-replacement-20261129/candidate
```
