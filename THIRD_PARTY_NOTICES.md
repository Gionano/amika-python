# Third-party development notices

The original Amika code is MIT licensed. Third-party code, SDKs, models, and artwork retain separate terms. This prototype does not confer distribution rights to a selected model.

- **PySide6 / Qt**: Qt for Python is available under LGPLv3/GPLv3 or commercial terms. See the installed PySide6, Addons, Essentials, and Shiboken license files and [Qt for Python licensing](https://doc.qt.io/qtforpython-6/licenses.html). Release review must include Qt and bundled FFmpeg codec notices and the obligations for the chosen licensing route.
- **PyAV 16.1.0**: the installed CPython 3.11 Windows x64 wheel declares `BSD-3-Clause`; its original `LICENSE.txt`, `AUTHORS.py` and `AUTHORS.rst` are retained through distribution metadata collection. PyAV's BSD license does not license its bundled FFmpeg and codec libraries. The wheel's `avcodec_license()` reports **LGPL version 3 or later**, while its build configuration enables `libx264` and `libx265` and the wheel contains both codec DLLs. Their separate terms, the configuration/license discrepancy, complete dependency notices and corresponding-source/relinking obligations need release review. This development wheel is not an approved release codec bundle. Exact installed-library versions and provenance are recorded in [native voice](docs/native-voice.md); see [PyAV source](https://github.com/PyAV-Org/PyAV) and [FFmpeg legal information](https://ffmpeg.org/legal.html).
- **live2d-py 1.0.0**: non-official Arkueid binding, MIT. Wheel and source provenance are recorded in [native rendering](docs/native-rendering.md).
- **Live2D Cubism Native**: Core/Framework and release terms are separate from the binding MIT license. Review [Live2D Open Software License](https://www.live2d.com/eula/live2d-open-software-license-agreement_en.html), [Proprietary Software License](https://www.live2d.com/eula/live2d-proprietary-software-license-agreement_en.html), and [release licensing](https://www.live2d.com/en/download/cubism-sdk/release-license/). The audited wheel does not supply all required SDK notices. Public redistribution remains gated.
- **Official Native SDK 5-r.5 development acquisition**: the user accepted both software agreements before the official archive was downloaded into ignored `.local/native-core-sdk/5-r.5/`. The Core header, Windows x64 DLL and original Core notices retain Live2D's copyright and Proprietary Agreement. They are excluded from the current source/distributable manifest. Exact hashes, ABI review and development-check boundaries are recorded in [Native Core SDK evidence](docs/native-core-sdk.md).
- **Official Framework Standard shaders**: seven unchanged GLSL 1.20 sources were selected from that same acquired archive for the standalone Python renderer. Their Live2D copyright and Open Software Agreement headers remain intact, alongside the original Framework `LICENSE.md`, `NOTICE.md` and `NOTICE.ja.md` in ignored local storage. There is no Framework redistribution list in that archive. The selected directory and receipt are not collected; the wheel's already bundled FrameworkShaders contain the same seven source bytes. The new diagnostic requires explicit local selection rather than using those wheel resources. Hashes, provenance, source contract and rendering scope are recorded in [native OpenGL](docs/native-opengl.md); SDK-derived adaptations retain their upstream terms and notices. Public redistribution remains unaccepted.
- **Python motion, expression and physics components**: independently authored modules consult public motion3/exp3/physics3 formats and the read-only Cubism Framework sources for encoding, frame ordering, fades and particle behavior. Consulted Framework code retains Live2D's Open Software Agreement; SDK-derived algorithms/adaptations retain that provenance and release-review boundary. See [native animation](docs/native-animation.md) for explicit compatibility profiles and remaining parity requirements. No Framework JavaScript runtime is embedded.
- **Python blink/breath and stabilization**: these native components likewise consult the read-only Framework behavior and retain its Live2D provenance/release boundary. Authored speech/idle/body/bank controllers follow the original Amika MIT source.
- **2D simplex noise adaptation**: `src/amika/avatar/synthetic_tracking.py` adapts the permutation/gradient convention of simplex-noise 4.0.3, Copyright (c) 2018, 2024 Jonas Wagner, MIT. Its full notice is retained in the module and reproduced below. No JavaScript noise runtime is embedded.
- The local prototype also collects the wheel's **FrameworkShaders** resources, required by its native renderer. These are third-party SDK shader sources, not private avatar assets. Their upstream terms and notices remain part of the unresolved public redistribution review.
- **PyOpenGL**, **NumPy**, **Pillow**, **httpx**, **websockets**, **MessagePack** and their transitive dependencies retain their installed license files. Prototype versions are recorded in `requirements-prototype.lock`.
- **packaging 26.3**: Python package/version/requirement/tag parsing and pinned marker evaluation retain its BSD-2-Clause and Apache-2.0 license files with its distribution metadata. The exact version is already recorded in the prototype lock. Marker evaluation uses only the declared target environment, without host discovery.
- **PyInstaller**: GPL with its bootloader exception. **Inno Setup**: upstream terms apply to the build tool and installer.
- **Models**: private Witch and IceGirl are opened locally for testing and never collected by packaging. An official Hiyori default candidate still requires an approved manifest with pinned provenance, hashes, terms, and notices. No default model is bundled yet.
- **Selected animation banks and SVG artwork**: explicit external selections remain pinned read-only runtime inputs. Their hashes may appear in renderer preferences, but their bytes are excluded from Git and packaging. Selection does not approve redistribution; asset terms require a separate release review.

These development notes identify release work; they are not a complete release notice bundle. `assets/manifest.json` records `releaseApproved: false`.

## Simplex noise MIT notice

Copyright (c) 2018, 2024 Jonas Wagner

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
