# Official Cubism Native Core: acquisition and ABI evidence

Current character scope is Witch only. The full repository-local SDK ZIP was
removed during the Witch-only cleanup because it contained eight other sample
characters (164 files, 24,148,351 uncompressed bytes). Historical acquisition and
hash records remain. The selected extracted Core DLL/header/legal files and
Framework shaders/legal files remain; they contain no sample models.

Reviewed on 2026-11-14 (Asia/Jakarta). This document records public upstream
evidence for the Native Core + Python integration, acquired header/DLL and scoped
real-model Core checks. Standalone Qt/OpenGL rendering evidence is recorded in
[the Python renderer notes](native-opengl.md); full controller parity remains open.

## Acquisition

The [official Native SDK download page](https://www.live2d.com/en/sdk/download/native/)
and its [static download metadata](https://cubism.live2d.com/sdk-native/js/download.js)
identify **Cubism 5 SDK for Native R5**, archive
`CubismSdkForNative-5-r.5.zip`, released **2026-04-02**, as the latest stable SDK.
The package supplies multiple platforms; select the Windows x64 Core files.

The public [Core README](https://github.com/Live2D/CubismNativeSamples/blob/a3a64f6cb327aafce380949e0f54fe51c4d773d9/Core/README.md)
and [redistribution list](https://github.com/Live2D/CubismNativeSamples/blob/a3a64f6cb327aafce380949e0f54fe51c4d773d9/Core/RedistributableFiles.txt)
describe these paths relative to the SDK's `Core/` directory:

| Artifact | Purpose |
| --- | --- |
| `include/Live2DCubismCore.h` | Authoritative C declarations, types and constants; retain locally for ABI review. |
| `dll/windows/x86_64/Live2DCubismCore.dll` | Windows x64 dynamic Core library; explicitly present in the public redistributable list. |
| `dll/windows/x86_64/Live2DCubismCore.lib` | Import library; unnecessary for a Python `ctypes` loader. |
| `LICENSE.md`, `RedistributableFiles.txt`, `CHANGELOG.md`, `README.md` | Review and pin with the acquired version. |

The inspected official NativeSamples tree at commit
`a3a64f6cb327aafce380949e0f54fe51c4d773d9` contains the Core documentation and
redistribution list, **but no C header or library**. The official Framework tree at
`45de21229a9faab9675525bc59deddbe089b0e95` contains
[`src/Live2DCubismCore.hpp`](https://github.com/Live2D/CubismNativeFramework/blob/45de21229a9faab9675525bc59deddbe089b0e95/src/Live2DCubismCore.hpp),
which only wraps `#include "Live2DCubismCore.h"` in a C++ namespace. It cannot
substitute for the missing C header.

The download page says:

> To download, please read and agree to the “Live2D Proprietary Software License
> Agreement” and “Live2D Open Software License Agreement”.

> Downloading or launching this software shall constitute consent to the Software
> License Agreement.

Its download buttons are initially disabled and the page contains an explicit
“I consent to the Software License Agreement” checkbox. A direct archive URL does
not remove this requirement. Initial research retrieved public documents,
metadata, repository inventories and the small wrapper include without acquiring
the SDK archive. This is not a claim that source acquisition is categorically
outside the agreements' assent language.

The user subsequently accepted both linked software agreements and authorized
the download with **“I accept; download the SDK”**. The official HTTPS archive was
acquired under ignored `.local/native-core-sdk/5-r.5/`. The initial extraction
selected the Core C header, Windows x64 DLL, README, changelog, license and
redistribution list. Seven unchanged official Standard OpenGL shaders and the
original Framework legal notices were subsequently selected for the Python
renderer. Sample/model assets were not extracted. The original 27,566,034-byte
SDK archive was removed in the Witch-only cleanup; its historical acquisition
metadata and exact hashes remain in that directory's `acquisition.json`. Shader
selection is recorded in `Framework/selected-assets.json` and
[the shader provenance notes](native-opengl.md).

After the user accepts acquisition terms, keep only the selected SDK components
in ignored repository-local storage; do not retain archives containing other
character models. Record the historical archive hash, extracted header hash, DLL hash, actual PE x64
machine type, exact exports and actual `csmGetVersion()` result. Confirm declarations
against that header before loading models. Do not bundle SDK headers, private
models or other package contents merely because the runtime DLL is listed for
redistribution.

## Version distinction

The SDK label, Core runtime version, MOC format version and API-reference revision
are separate values.

- SDK download metadata identifies **Native 5-r.5**.
- The official [Core changelog](https://github.com/Live2D/CubismNativeSamples/blob/a3a64f6cb327aafce380949e0f54fe51c4d773d9/Core/CHANGELOG.md)
  records Core **06.00.0000** on 2025-08-26 and **06.00.0001** on 2026-01-08,
  with an offscreen opacity calculation fix. The actual acquired DLL must still
  establish its own version; changelog evidence alone cannot pin its binary.
- The official English API reference is **r15**, updated **2025-10-30**:
  [NativeCoreAPIReference_en_r15.pdf](https://cubism.live2d.com/sdk-doc/reference/NativeCoreAPIReference_en_r15.pdf).
- The reference describes `csmVersion` as an unsigned 32-bit value with major in
  bits 24..31, minor in bits 16..23 and patch in bits 0..15 (PDF page 55).
  A major version change may change MOC compatibility.
- `csmMocVersion` is an unsigned integer format identifier. Compare the selected
  bytes' `csmGetMocVersion()` result with `csmGetLatestMocVersion()`; do not compare
  it numerically with the SDK label or Core semantic version.

The reference labels the new rendering APIs available from “5.3.00”. That text
must not be translated into an unverified numeric DLL version pin: the current
Core changelog uses the 6.0 version family.

## Documented interface and ownership

The following describes the public r15 reference. It is **documentation evidence,
not a hash-verified header profile**. Ambiguous descriptions below must be resolved
using the acquired header before actual DLL calls.

| API or type | Documented C interface | PDF page |
| --- | --- | --- |
| `csmGetVersion`, `csmGetLatestMocVersion` | No arguments; unsigned integer return. | 55–56 |
| `csmGetMocVersion` | Memory address and `const unsigned int size`; `csmMocVersion` return. The earlier snippet supplies `const void*`. | 16, 57 |
| `csmReviveMocInPlace` | `void* address`, `const unsigned int size`; `csmMoc*` return, null on failure. | 60 |
| `csmGetSizeofModel` | `const csmMoc*`; `unsigned int` size return. | 61 |
| `csmInitializeModelInPlace` | `const csmMoc*`, `void* address`, `const unsigned int size`; `csmModel*` return. | 62 |
| `csmUpdateModel` | `csmModel*`; no return value. | 63 |
| `csmReadCanvasInfo` | `const csmModel*`, two `csmVector2*` outputs, one `float*` output; no return value. | 64 |
| `csmGetRenderOrders` | `const csmModel*`; `const int*` return. | 65 |
| Parameter/part/drawable/offscreen counts | Model pointer; `int` return. | 66, 76, 81, 100 |
| Parameter/part/drawable IDs | Model pointer; `const char**` return, one string pointer per counted element. | 67, 77, 82 |
| Parameter limits/defaults, evaluated drawable/offscreen opacity | Model pointer; float-array pointer return. | 69–71, 87, 102 |
| `csmGetPartOpacities` | `csmModel*`; writable `float*` return. | 78 |
| `csmGetParameterRepeats` | `csmModel*`; `const int*` return. | 73 |
| Drawable constant/dynamic flags | Model pointer; `const csmFlags*`, where `csmFlags` is `unsigned char`. | 83–84 |
| Drawable positions and UVs | Model pointer; `const csmVector2**` jagged array; `csmVector2` is consecutive `float X`, `float Y`. | 91–92 |
| Drawable vertex/index counts | Model pointer; `const int*` return. | 90, 93 |
| Drawable triangle indices | Model pointer; `const unsigned short**` jagged array. | 94 |
| Drawable/offscreen masks | Model pointer; `const int**` jagged array, with separate mask counts. | 88–89, 106–107 |
| Drawable/offscreen multiply and screen colors | Model pointer; `const csmVector4*`; consecutive float `X`, `Y`, `Z`, `W`. | 96–97, 104–105 |
| `csmResetDrawableDynamicFlags` | `csmModel*`; no return value; call after drawing, before the next evaluation cycle. | 95 |

MOC bytes require **64-byte alignment**; model storage requires **16-byte
alignment**. Both buffers belong to the caller and must stay alive. Core returns
addresses inside those buffers; release the allocated backing storage, not the
opaque pointer as if it were separately allocated. Every model derived from a MOC
must be disposed before its MOC backing storage (PDF pages 18, 60 and 62).

Arrays use structure-of-arrays and pointer-to-pointer layouts. Each inner array
must be bounded by its corresponding count; there is no single flat vertex or
mask array. A drawable whose index count is zero may contain an address belonging
to another drawable: never dereference its triangle pointer (PDF page 94).
Readback data must be copied before model update/closure and remain inside the
owning isolated native worker. No Core-owned pointer belongs in parent IPC.

The public Core README specifies `__stdcall` for **Windows x86** dynamic libraries.
This project targets **Windows x64**, where the platform x64 calling convention
applies; an x86 artifact must be rejected rather than loaded with a different
loader. Opaque Core structures must not be reconstructed using private offsets.

## Render order, flags and documentation conflicts

Reference r14 changed `csmGetDrawableRenderOrders` to **`csmGetRenderOrders`**;
r15 clarifies the combined array. Its length is
`csmGetDrawableCount(model) + csmGetOffscreenCount(model)`. The initial entries
are the drawables in drawable ID order; subsequent entries are offscreen objects
in offscreen ID order. The stored values determine rendering order across both
types. Sorting only drawables silently loses modern offscreen composition
(PDF pages 3, 44–45 and 65).

The documented constant flag bits are additive `1<<0`, multiplicative `1<<1`,
double-sided `1<<2` and inverted mask `1<<3`. Dynamic flags use visible `1<<0`,
visibility change `1<<1`, opacity change `1<<2`, draw-order change `1<<3`,
render-order change `1<<4` and vertex-position change `1<<5` (PDF pages 40–42).
The text also names blend-color change, but does not provide its numeric enum in
that snippet. Do not guess further bits. Modern blend-mode and offscreen APIs
also require the acquired header and renderer behavior review.

The public reference has observable inconsistencies:

1. `csmHasMocConsistency`'s individual entry lists an extra MOC argument on PDF
   page 109, but the earlier working example calls
   `csmHasMocConsistency(mocMemory, mocSize)` on page 15.
2. `csmGetParameterValues`'s return is described as `const float*` on page 72,
   while parameter-operation examples require writing the returned values.
3. `csmGetOffscreenConstantFlags`'s return is described as `const int*` on page
   108, while its own typedef and the earlier usage example use `csmFlags`, an
   unsigned byte, on pages 51 and 108.
4. Old render-order names remain in portions of the contents and example text,
   despite the explicit new API entry and changelog.

These conflicts initially blocked DLL/model verification. The acquired 5-r.5
header resolves them: `csmHasMocConsistency(void*, unsigned int)` takes two
arguments; `csmGetParameterValues(csmModel*)` returns writable `float*`;
`csmGetOffscreenConstantFlags(const csmModel*)` returns `const csmFlags*`; and
`csmGetRenderOrders(const csmModel*)` is the current symbol. Header enums also
confirm the blend-color-change flag as `1<<6`. The full bridge declaration and
ownership review must precede DLL execution; plausible fixture arrays cannot
substitute for that comparison.

## Core versus the Python application

Core evaluates model data and supplies geometry/state; it **does not provide
drawing functions**, motion managers, physics composition or the complete
Framework renderer (PDF pages 7–10). A Core bridge can expose standalone
evaluation, evaluated drawable opacity/visibility, part-opacity readback and
model geometry. Python must still own motion/action tracks, expression and
physics controllers, frame composition, Qt/OpenGL drawing and renderer state.

Modern offscreen objects, clipping, blend modes and render-state restoration
must be supported or refused explicitly. Passing an API/export check alone is
insufficient. The existing isolated model snapshot, owned-process lifecycle and
bounded IPC contracts remain applicable to an official-Core worker. Keep the
existing binding as the scoped feasibility renderer until the new path has
same-model semantic and native-frame evidence. No private model is admitted or
published by this documentation review.

## Development and release licensing

The [SDK release-license page](https://www.live2d.com/en/sdk/license/) explicitly
states **“License only required upon releasing your content. Not during trial or
development.”** It offers free verification/development subject to both software
agreements. Software agreement acceptance for acquisition is separate from a
Publication License Agreement for release.

The [Proprietary Agreement](https://www.live2d.com/eula/live2d-proprietary-software-license-agreement_en.html)
reviewed here is version **2.1**, revised **2025-02-03**:

- Section 1.15 limits Redistributable Code to the SDK's own
  `RedistributableFiles.txt`, an agreement appendix, or separate Live2D permission.
  Sections 5.2.1–5.2.4 impose conditions including application functionality,
  equivalent end-user protection and redistribution on an **“as is basis.”**
- Sections 1.5 and 2.1 describe Expandable Applications using an indefinite number
  of models, explicitly including avatars. Sections 2.1 and 2.2 require advance
  review and a special publication agreement for expandable release; the ordinary
  individual/small-enterprise exemption excludes that category.
- Amika's arbitrary avatar-import feature strongly matches these examples. Treat
  release classification/approval as an unresolved Live2D review requirement;
  this review is not a determination already made by Live2D.
- Sections 6.1, 6.2 and 6.4 prohibit unauthorized modification, bundling and reverse
  engineering of Core. A Python public-ABI bridge must not modify Core or infer
  its private structures.

The [Open Software Agreement](https://www.live2d.com/eula/live2d-open-software-license-agreement_en.html)
applies separately to Framework/components. Section 2.1 allows use, copy and
alteration under its conditions. Sections 4.2, 5.6 and 5.7 retain Live2D rights,
restrict incompatible licensing/relicensing and protect notices. A Python
adaptation of SDK implementation remains SDK-derived code with its required
provenance and licensing; changing language does not make it unrestricted
Amika-owned code. The Open Agreement preamble additionally names obtaining a
source-code repository as an assent event.

Sample/default avatar permissions are separate from Core permissions. The
release manifest needs an independently reviewed model license, notices and
approval. Nothing here approves a default avatar, release package or external
license submission. The release page requests completing its release agreement
at least one month before release.

## Python bridge and development checks

The repository now contains a header-reviewed `ctypes` bridge in
`src/amika/avatar/native_core.py`, static pinned DLL admission in
`native_core_admission.py`, parameter-only motion controllers in
`native_motion.py`, and a supervised headless worker in `native_core_probe.py`.
The bridge exposes owned parameter/part state, explicit evaluation, immutable
drawable snapshots and the combined drawable/offscreen render-order array.
All **39 bound signatures** match the exact acquired header. The rendering
extension adds `csmGetPartParentPartIndices`, `csmGetDrawableBlendModes`,
`csmGetDrawableMultiplyColors`, `csmGetDrawableScreenColors` and
`csmGetDrawableParentPartIndices` to the initial 34-signature bridge. The reviewed
profile is `cubism-native-sdk-5-r.5-core-6.0.1`, restricted to packed version
`0x06000001`. `VERIFIED_HEADER_SHA256` pins the header listed below. A missing
header review still fails with `header_unverified`; there is no old render-order
fallback. Deterministic fixtures remain separate from actual model checks.

The motion foundation validates linear, Bezier, stepped and inverse-stepped
parameter curves. Idle and action tracks have independent tokens, cancellation
and outgoing fades; composition returns the idle state to save before applying
the final action state. Model/PartOpacity targets, user events and absent Core
parameter IDs are refused. Loop correction, expressions, physics, offscreen
drawing and full animation parity remain separate work.

Run deterministic checks from the repository in PowerShell:

```powershell
.\.venv\Scripts\python.exe -m pytest -q tests/test_avatar_native_core.py tests/test_avatar_native_core_admission.py tests/test_avatar_native_core_probe.py tests/test_avatar_native_motion.py
.\.venv\Scripts\python.exe -m ruff check src tests scripts
```

Metadata preparation uses an explicitly selected model and an exclusive new
repository-local report. It neither copies assets nor loads Core:

```powershell
.\.venv\Scripts\python.exe scripts/probe_native_core.py --prepare-only --model '..\my waipu\public\models\魔女\魔女.model3.json' --report '.local\native-audit\native-core-preparation-new.json'
```

Historical selected Witch and IceGirl metadata catalogues were prepared on 2026-11-14
(`native-core-prepared-witch.json` and `native-core-prepared-icegirl.json` under
ignored `.local/native-audit/`). These results establish metadata admission only.

The source-only probe requires `--model`, `--dll`, `--sha256`,
`--data-dir` and `--report`; DLL and storage paths must be inside repository
`.local`. It stages an immutable owned model snapshot and loads Core only in a
Job Object-protected child. Bounded JSON IPC, deadlines, cancellation, child exit,
DLL/snapshot pins and cleanup fence success. Geometry remains in the worker;
reports contain counts and hashes of three evaluated frames.

The same-model check composes synthetic parameter-only idle/action curves,
verifies action cancellation preserves idle state, exercises actual parameter
and part write/readback, and inspects geometry after explicit evaluation. It
prefers a standard pose parameter and requires changed vertex hashes, rather
than accepting an unused parameter or changes in dynamic flags alone.

Both real models pass with actual Core **6.0.1**:

| Model | MOC format | Parameters | Parts | Drawables | Offscreens |
| --- | --- | --- | --- | --- | --- |
| Witch | 5 | 279 | 220 | 617 | 0 |
| IceGirl | 4 | 246 | 137 | 363 | 0 |

Each reports three distinct vertex hashes for baseline, composed action and
remaining idle poses, successful parameter/part readback, separate track
cancellation, disposed model, stopped child and cleaned snapshot. Ignored
reports are `.local/native-audit/native-core-pose-witch.json` and
`native-core-pose-icegirl.json`. The earlier IceGirl range-based diagnostic had
unchanged geometry; it is superseded by this stronger pose check.

These source-only results establish the scoped public Core behavior on the
selected models. Python getters conservatively require returned storage inside
owned MOC/model buffers and UTF-8 IDs; other models may fail that admission.
The subsequent standalone Python Qt/OpenGL renderer has actual source/frozen frame
evidence for both models, documented in [native OpenGL](native-opengl.md). It
supports normal/additive/multiply drawing, ordered repeated masks, normal/inverted
clipping and multiply/screen colors; nonzero offscreens and enhanced blend modes
are refused. These checks do not establish full controller parity or production
integration. The existing `live2d-py` setup/ordinary avatar overlay remains in use;
microphone and release acceptance are unchanged.

## Saved evidence

Public research is in ignored `.local/native-core-research/`. `sources.json`
records URLs, successful HTTP statuses, byte sizes and SHA256 hashes;
`documented-api-summary.json` is an extraction aid, not an ABI profile. HTML
page hashes can change due to dynamic page content; pin the reviewed response,
then recheck terms during acquisition.

| Reviewed response | SHA256 |
| --- | --- |
| API reference r15 PDF | `4b457fc8446f475c66f97e03d12703c333bacbaef981ce3c73c90a32a7214529` |
| Native download metadata | `da068ecdc315e9fea73b603b5b0d7a9a1e72747e6e140030be9d7dc6c9d2da97` |
| Native download page | `12fcad90f9733d45c9907393f773f07069a500618c1ff51cac2cb7fc257dabcf` |
| Proprietary Agreement | `e7b4ffc6c636de2cfdd6d2eed6a4e43fa7034e7f15a0c3a15f1603dbb3b4c2b6` |
| Open Agreement | `a8274bf5f461335738791e9f392eb3f3684eaa22cbb4dfe1f3f887c3586a8d82` |
| Release-license page | `f08b5e71430ac22f36438dd8136633583bc275666cb63ec3917268eadd12739c` |
| Pinned Core changelog | `21556a2d10d8fe8aa5f9ff61786eed77b02f9595a8d8e713ba12de4e291c8327` |
| Pinned Core redistribution list | `7fc84de68c192319cb0f8f724ba2c3aa374dc5385900af32d11ffe6a248c6b68` |

Acquired official SDK evidence (2026-11-14):

| Artifact | Bytes | SHA256 |
| --- | --- | --- |
| Native 5-r.5 archive (historical; removed) | 27,566,034 | `7ff3a4bbc19c0a8728965aa522ab77eb11b252916453e68a8a78d3b71188bb12` |
| Core C header | 20,966 | `6f1802780d1eb36ff39705e0764f9eeed9b41c313a13ac155270c6f4ad51d53f` |
| Windows x64 Core DLL | 249,800 | `d883c00d114fdf6cef61f439feb23e02d000fdf683e092803010470b80dfaf09` |

Static DLL admission passed: PE64 machine `0x8664`, 55 exported Core names,
all required candidate symbols present, sole dependency `KERNEL32.dll`, no
required forwarded exports or delay imports. This inspection did not load the
DLL. The extracted changelog and redistribution-list hashes match the previously
reviewed official NativeSamples files exactly. `Core/LICENSE.md` retains its
Proprietary Agreement link; the x64 DLL is listed for redistribution while the
header is not. Acquisition does not approve a release bundle.

Next verification evidence: offscreen/enhanced blend support where required,
remaining controller semantics, full application/lifecycle integration and release
review. Scoped frozen rendering success does not complete those gates.
Physical audio and mixed-DPI hardware gates are unchanged by this review.
