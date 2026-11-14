# Python OpenGL renderer and official shader resources

Reviewed on 2026-11-14 (Asia/Jakarta). This records the resource boundary and
shader contract for the new native renderer. Resource admission and deterministic
fixtures are separate from actual rendered-model, frozen, hardware and release
acceptance recorded in [STATUS.md](../STATUS.md).

## Source and admission

The user accepted the Live2D software agreements before official Native SDK
5-r.5 acquisition. Its retained archive has SHA256
`7ff3a4bbc19c0a8728965aa522ab77eb11b252916453e68a8a78d3b71188bb12`.
The extraction rechecked that hash and copied only the seven selected Standard
shader files and original Framework legal notices. No shader bytes were changed;
no sample/model assets were extracted.

Selected development sources are under ignored
`.local/native-core-sdk/5-r.5/Framework/src/Rendering/OpenGL/Shaders/Standard/`.
The receipt is `Framework/selected-assets.json`; the original `Framework/LICENSE.md`,
`NOTICE.md` and `NOTICE.ja.md` accompany the extraction. Their hashes are
`b367cb8009a392894796baac33dc43e4918462f457574b4a81ceb7bbf7c86803`,
`96185d14a8c74d5f4d7533ca04a30dfae0c4425901cd1be9b368fc978cac0832` and
`2176dc027bb8960e186db8c9f9888528a8c9aa368a5d02274070b5633de6620c`.
No Framework `RedistributableFiles.txt` exists in this archive; the Core list is
a separate artifact.

`src/amika/avatar/native_shaders.py` implements profile
`cubism-native-sdk-5-r.5-standard-glsl120`:

- `load_shaders(selected_directory)` returns immutable filename-to-text copies.
- `pin_shaders(selected_directory)` retains file and ancestry read pins until
  context exit. Windows pins deny file writes/deletion and directory replacement.
- The directory must be explicitly selected, canonical and inside this
  repository's `.local`. Source and frozen diagnostics derive that boundary from
  the existing strict repository layout; frozen probes require the known
  `dist/Amika/Amika.exe` layout. There is no module-directory or installed-SDK
  fallback and no source manifest can override the compiled hashes.
- Admission rejects missing, changed, oversized, hardlinked/reparse or invalid
  text assets. Each source is bounded to 64 KiB and verified before returning.
  No source transformation, GLSL generation, compilation or OpenGL initialization
  occurs in this loader.

The selected directory and receipt are not collected. The ordinary renderer's
already bundled wheel FrameworkShaders contain the same seven Standard shader
bytes; the animation bundle audit verifies this provenance. The new diagnostic
still requires explicit `.local` selection and does not fall back to the wheel.
Their Live2D copyright and Open Software Agreement headers are unchanged. SDK-derived shader
or implementation adaptations retain their provenance and notices; language
changes do not relicense them as unrestricted Amika MIT code. Development
acquisition does not approve expandable-avatar publication. See
[SDK terms and evidence](native-core-sdk.md) for separate release requirements.

## Shader contract

The unchanged sources declare GLSL `#version 120` and use `attribute`, `varying`,
`texture2D` and `gl_FragColor`. The development renderer requests a desktop
OpenGL compatibility context. A strict Core-profile rewrite would be a
separate documented SDK-derived adaptation; the loader does not perform one.

| Program key | Vertex source | Fragment source |
| --- | --- | --- |
| `normal` | `VertShaderSrc.vert` | `FragShaderSrc.frag` |
| `masked` | `VertShaderSrcMasked.vert` | `FragShaderSrcMask.frag` |
| `inverted` | `VertShaderSrcMasked.vert` | `FragShaderSrcMaskInverted.frag` |
| `setup_mask` | `VertShaderSrcSetupMask.vert` | `FragShaderSrcSetupMask.frag` |

The input attributes are `a_position` (`vec4`) and `a_texCoord` (`vec2`). Every
vertex shader flips source texture V exactly once; texture upload must not add a
second vertical flip. Ordinary drawing uses `u_matrix`; masked drawing also uses
`u_clipMatrix`, transforming model positions to mask UV coordinates in `[0,1]`.
Textures use `s_texture0`, and the mask texture uses `s_texture1`.

The selected ordinary fragment shaders take straight RGBA texture data and
straight `u_baseColor`. They apply `u_multiplyColor` and `u_screenColor`, then
premultiply resulting RGB by alpha before output. Passing a base color or
texture already premultiplied would multiply alpha twice. Neutral colors are
multiply `(1,1,1,1)` and screen `(0,0,0,0)`.

Mask setup uses `u_clipMatrix` in NDC and `u_baseColor` as the NDC rectangle;
the full mask rectangle is `(-1,-1,1,1)`. A single red-channel mask uses
`u_channelFlag=(1,0,0,0)`, white clear, and
`glBlendFuncSeparate(GL_ZERO, GL_ONE_MINUS_SRC_COLOR, GL_ZERO, GL_ONE_MINUS_SRC_ALPHA)`.
The normal masked fragment reads the selected channel of `1-texture(mask)`;
the inverted fragment takes the complement of that mask value. The mask setup
shader samples texture alpha, independently of ordinary drawable opacity.
Mask-source geometry therefore draws even when its ordinary visibility or
opacity would suppress a normal draw.

## Verified resource checks

All seven extracted shader hashes match the pinned loader profile. A manual
source-only load returned seven unchanged GLSL 1.20 sources; no shader was
compiled or native renderer/model executed during that resource check.

The deterministic loader suite passes **26 tests**, including a real Windows
sharing-lock check and source/frozen containment fixtures. Run from this
repository:

```powershell
.\.venv\Scripts\python.exe -m pytest -q tests/test_avatar_native_shaders.py --basetemp=.local/pytest-native-shaders-final
.\.venv\Scripts\python.exe -m ruff check src/amika/avatar/native_shaders.py tests/test_avatar_native_shaders.py
```

These checks establish resource admission. Renderer fixtures and actual model
frames are separate evidence below.

## Standalone Python renderer

`src/amika/avatar/native_gl.py` is an independently authored Python renderer
above immutable evaluated Core geometry. `NativeGLRenderer.draw()` never
evaluates Core. It sorts by Core render order, draws normal/additive/multiply
blend modes (packed values **0/1/2**), applies multiply/screen colors and supports
normal and inverted clipping. Nonzero offscreen counts and enhanced or alternate
alpha blend modes fail admission explicitly.

Clipping uses full-frame mask surfaces, rather than a translation of the SDK's
packed-mask atlas renderer. Mask references preserve their original order and
multiplicity: repeated drawable indices are valid and each reference draws.
A tuple identical to the most recently generated mask reuses that surface
until a different mask tuple is generated, including across intervening unmasked
or skipped drawables. Raw mask counts may exceed drawable count within the
**65,536-reference aggregate budget**; every referenced drawable index must
still be valid.

The renderer preserves and restores touched caller GL state and checks closure
of owned programs, textures, buffers, vertex arrays and framebuffer resources.
`native_gl_probe.py` supervises the diagnostic in an owned child, stages an
immutable model snapshot and retains reviewed DLL/shader pins through cleanup.
This diagnostic is separate from setup's existing `live2d-py` avatar path.

Run the deterministic renderer/probe checks without loading Core or opening a
model:

```powershell
.\.venv\Scripts\python.exe -m pytest -q tests/test_avatar_native_gl.py tests/test_avatar_native_gl_probe.py --basetemp=.local/pytest-native-gl-new
.\.venv\Scripts\python.exe -m ruff check src/amika/avatar/native_gl.py src/amika/avatar/native_gl_probe.py scripts/probe_native_gl.py tests/test_avatar_native_gl.py tests/test_avatar_native_gl_probe.py
```

## Actual source and frozen rendering evidence

Both explicitly selected models passed standalone source and frozen diagnostics on
2026-11-14 with the acquired official Core **6.0.1**. Each rendered **7 frames**
at **420 × 620**, DPR **1.0**. Three captured pose samples at evaluated
generations **3/5/7** have three distinct framebuffer hashes and three distinct
vertex hashes.

| Model | Parameters | Drawables | Offscreens | Last draw calls | Last mask passes |
| --- | --- | --- | --- | --- | --- |
| Witch | 279 | 617 | 0 | 413 | 18 |
| IceGirl | 246 | 363 | 0 | 264 | 9 |

All four reports contain transparent, partial-alpha and opaque pixels, successful
framebuffer restoration, closed GL resources/model, stopped workers and cleaned
snapshots. The final ignored reports under `.local/native-audit/` are
`native-gl-source-witch-stable.json`, `native-gl-source-icegirl-stable.json`,
`native-gl-frozen-witch-stable.json` and `native-gl-frozen-icegirl-stable.json`.
For each model, the three captured framebuffer and vertex hashes are identical
between source and frozen runs. The earlier fixed IceGirl result also passes;
the failed diagnostic that incorrectly refused legitimate repeated mask
references is retained separately.

The frozen checks used a Windows-only PATH with `PYTHONHOME` and `PYTHONPATH`
removed. The rebuild in `.local/build-native-gl.log` completed and its bundle
audit reported `prototype_bundle_valid: true`, no failures and
`release_accepted: false`. This is development-host evidence, not a clean-machine
installation check.

To repeat the source check, select a model and new `.local` output paths. The
optional screenshot contains the selected avatar and remains ignored:

```powershell
$coreDll = '.local/native-core-sdk/5-r.5/Core/dll/windows/x86_64/Live2DCubismCore.dll'
$coreHash = 'd883c00d114fdf6cef61f439feb23e02d000fdf683e092803010470b80dfaf09'
$shaderDir = '.local/native-core-sdk/5-r.5/Framework/src/Rendering/OpenGL/Shaders/Standard'
.\.venv\Scripts\python.exe scripts/probe_native_gl.py --model '<selected model3.json>' --dll $coreDll --sha256 $coreHash --shaders $shaderDir --data-dir .local/native-audit/gl-new-data --report .local/native-audit/gl-new.json --screenshot .local/native-audit/gl-new.png
```

The application entry point exposes the same diagnostic as
`--native-core-render-probe`, using `--avatar`, `--core-dll`, `--core-sha256`,
`--shader-dir`, `--data-dir` and `--report`. Official selected Core/shader files
remain external to the frozen bundle. Using the same selected variables above,
the corresponding frozen diagnostic is:

```powershell
.\dist\Amika\Amika.exe --native-core-render-probe --avatar '<selected model3.json>' --core-dll $coreDll --core-sha256 $coreHash --shader-dir $shaderDir --data-dir .local/native-audit/gl-frozen-new-data --report .local/native-audit/gl-frozen-new.json --screenshot .local/native-audit/gl-frozen-new.png
```

## Frame admission and native calls

The eager snapshot API retains detached immutable tuples and canonical geometry
bytes. The Witch production path opts into buffered snapshots after neutral
framing setup; GL consumes their copied byte layout without building coordinate
tuples. Accurate tuple properties remain available on demand.
All native counts, full spans, finite coordinates, local references and copied
scalar state are checked before publication. Tuple reuse requires freshly copied
byte equality; no mutable view or native pointer leaves the Core owner.

GL uses one packed frame upload, bounded local indices and base-vertex drawing
when the actual desktop context supports it. Foreign or changed snapshots retain
strict admission. Frame-local state caching never assumes caller or Qt state.

On the verified Windows context, published APIENTRY draw functions are resolved
from that exact retained Qt context. Qt handles uniform calls; PyOpenGL retains
attribute pointers, uploads, queries and restoration. Qt pointer wrappers failed
actual offset admission and are not used. No shared PyOpenGL error handler is
disabled: explicit upload/frame/restoration checks still reject pending GL errors.
Actual offscreen comparisons, single-model timings and failed feasibility checks
are recorded separately in `STATUS.md`; fixtures cannot establish native binding
or sustained performance acceptance.

## Remaining gates

The reports establish scoped rendered-model feasibility. Applied capture
affinity is not measured capture exclusion: `physical_capture_verified`,
`mixed_dpi_verified` and `full_animation_parity` are all **false**. Seven frames
and synthetic parameter poses do not establish the original animation behavior
or long-running lifecycle performance.

An optional `--animate` diagnostic now composes motion targets, exp3 expressions
and physics3 components before drawing. Its supported profiles, source/frozen
commands and remaining controller boundaries are in [native animation](native-animation.md).
Next work includes offscreen/enhanced blending where selected models require it,
authored speech/idle/body/bank controllers and full visual composition.
Production integration must preserve the existing
snapshot/process/Qt ownership boundaries and establish full same-model controller
behavior and lifecycle beyond this bounded source/frozen diagnostic. Actual
mixed-DPI hardware, capture backends, GPU reset,
Windows suspend/resume and release acceptance remain separate gates.
