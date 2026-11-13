# Cubism public API audit

Current character scope is Witch only. IceGirl and other character models are
retired. The dated API research, dual-model measurements and prior renderer
decisions below are historical evidence; current rendering and release
acceptance focus on Witch. Latest integration status belongs in `../STATUS.md`.

Original binding audit: **2026-11-13 (Asia/Jakarta)**. Official Core follow-up:
**2026-11-14**.

**Decision: retain the audited `live2d-py==1.0.0` wheel.** No reviewed released
replacement or current upstream API closes Amika's remaining renderer gate.
Current upstream source is research evidence, not an installed or accepted
replacement. Full animation and release acceptance remain open.

The historical official Native Core follow-up provided a separate Python `ctypes`
bridge reviewed against SDK 5-r.5's actual C header. After the user's explicit
software agreement, isolated Witch/IceGirl checks passed on Core 6.0.1 for parameter
and part readback, standalone evaluation, evaluated drawable snapshots and
independently composed synthetic idle/action tracks. Both demonstrate changed
vertex hashes and clean worker/snapshot shutdown. This resolves access to those
Core APIs in the new path; the existing wheel's surface remains unchanged.
Python drawing, clipping/blending/offscreen state and full controller semantics
remain unverified, so the old renderer stays active. See
[Native Core evidence and reproduction](native-core-sdk.md).

## Provenance

| Item | Verified value |
| --- | --- |
| Package | Non-official `live2d-py`, maintained by Arkueid |
| Repository | `Arkueid/live2d-py` now redirects to `EasyLive2D/live2d-py` |
| Latest published release | `1.0.0`; GitHub release published 2026-09-30 |
| Release source | Tag `v1.0.0`, commit `35f686412470ea25718fa9c76ee4f1809f6a8506` |
| Windows wheel | `live2d_py-1.0.0-cp311-abi3-win_amd64.whl` |
| Wheel SHA256 | `5489e08b77c0b97584bc5346b58d6877db23a9ba94c83665a450ed8a5d6d6c8d` |
| Python support | PyPI declares Python `>=3.11`; the pinned wheel has been exercised with CPython 3.11 x64 |
| SDK reported by installed extension | Cubism Native SDK `5-r.5` |
| Current upstream source inspected | `main` at `14ddbabf4584bfda18bcbacc8bd3d983c3ac52ac`, pushed 2026-10-28 |
| Current-main change description | Wayland/Vulkan rendering fixes and related maintenance |

Primary provenance: [PyPI metadata](https://pypi.org/pypi/live2d-py/json),
[release](https://github.com/EasyLive2D/live2d-py/releases/tag/v1.0.0),
[release source](https://github.com/EasyLive2D/live2d-py/tree/35f686412470ea25718fa9c76ee4f1809f6a8506),
and [inspected main commit](https://github.com/EasyLive2D/live2d-py/commit/14ddbabf4584bfda18bcbacc8bd3d983c3ac52ac).
The version string alone does not establish equivalence to the pinned wheel.

## Executable availability and renderer gate

`src/amika/avatar/capabilities.py` now inspects the actual public callable model
surface and bounded PE64 artifact bytes without creating a model, initializing
Cubism, or opening a device. It reports method availability separately from
behavioral verification. Inspection reads the extension file; it does not inspect
private native objects or claim proof about arbitrary code already in memory.

The audited native extension SHA256 is
`1799fbfcae3fd60ea6ec141d79b626197634239848a4a74eb121fad0589afd5a`.
Its sole export is `PyInit__live2d`, and its import table contains no separate
Cubism Core DLL. The audited callable public-surface SHA256 is
`cdf8c547173ad195cc5bd04b7df49725187484a1053910e86b5dc51aa4c9fa1e`
(sorted method names joined with LF, without a trailing LF).
Matching these identities establishes the inspected baseline, not animation or
distribution acceptance. Changed versions, SDK metadata, artifact bytes, or
method aliases are unreviewed candidates.

```powershell
.venv/Scripts/python.exe scripts/audit_cubism.py --report .local/native-audit/cubism-contract-audit.json
.venv/Scripts/python.exe scripts/audit_cubism.py --require-renderer-contract
.venv/Scripts/python.exe -m pytest tests/test_avatar_capabilities.py -q --basetemp .local/pytest-cubism-capabilities
```

Ordinary inspection exits 0 when the public inspection completes; the report
retains `full_renderer_contract_passed: false`. Requiring the full contract
exits 2 while its blockers remain. Reports use explicitly selected new JSON
paths inside this repository's `.local`; existing reports are not overwritten.
The in-process `require_renderer_contract()` accepts the immutable audit rather
than a serialized report, and cannot be unlocked by changing JSON booleans.

Independent motion ownership, part-opacity readback, evaluated drawable state,
standalone Core evaluation and the renderer-target contract remain blockers.
Same-model frame behavior, native visual parity and distribution approval also
remain unverified. This gate currently has no approved full-renderer adapter;
adding candidate method names cannot supply missing semantics. A future vetted
integration must add its owning behavioral and native acceptance evidence before
this policy changes. The deterministic fixtures cover that separation, shadowed
or fabricated public methods, immutable/report tampering, candidate identity,
and bounded malformed PE data; they provide no model or device acceptance.

## Public capability comparison

| Requirement | Pinned 1.0.0 | Inspected current main | Result |
| --- | --- | --- | --- |
| Parameter IDs, values, limits and writes | Public APIs; parameter access and clamped composition exercised locally | Corresponding public methods remain | Available foundation |
| Part access | IDs and opacity setter are public; no public part-opacity getter in the inspected method table | Same relevant surface | Insufficient for arbitrary native part-state readback |
| Independent idle/action ownership | One native motion manager; start/update/stop APIs have no independent manager or layer handle | Still one `mProxy._motionManager` | Missing |
| Drawable geometry | IDs, vertices and indices are public | Corresponding methods remain | Geometry alone is insufficient |
| Evaluated drawable opacity and visibility flags | No public getters | No added getters | Required visible-bounds readback missing |
| Drawable render order | No public getter | No added getter | SDK owns drawing order; getter absence alone does not block the authored port |
| Core evaluation separate from rendering | `Draw()` performs Core update before drawing | `Draw()` still performs Core update | No public split for an active rendered model |
| Fine-grained composition | Separate parameter load/save, motion, blink, expression, breath and physics updates | Corresponding methods remain | Authored pose insertion is possible; independent action ownership is still missing |
| Explicit native framebuffer state | No public renderer-target control in the inspected surface | No added control | Existing Qt FBO probe is partial evidence only |
| Validated in-memory model metadata | Public `LoadFromJsonString`; exercised locally despite omission from the type stub | Removed from the public method table; path loader now returns `ValueError` for failed version detection | An upgrade requires loader-contract review |

The public model-method table comparison found **no additions** on the inspected
main commit and removal of `LoadFromJsonString`. The audit used wrapper source,
not only the incomplete type stub:

- [Pinned Python wrapper](https://github.com/EasyLive2D/live2d-py/blob/35f686412470ea25718fa9c76ee4f1809f6a8506/Wrapper/PyModel.cpp)
- [Current Python wrapper](https://github.com/EasyLive2D/live2d-py/blob/14ddbabf4584bfda18bcbacc8bd3d983c3ac52ac/Wrapper/PyModel.cpp)
- [Current motion update](https://github.com/EasyLive2D/live2d-py/blob/14ddbabf4584bfda18bcbacc8bd3d983c3ac52ac/Live2D/V3/src/Model.cpp#L367)
- [Current draw implementation](https://github.com/EasyLive2D/live2d-py/blob/14ddbabf4584bfda18bcbacc8bd3d983c3ac52ac/Live2D/V3/src/Model.cpp#L1063)

The read-only [original-source audit](reference-native-contracts.md) distinguishes
authored requirements from SDK internals. The original renderer sorts Core render
orders inside the SDK; authored JavaScript consumes opacity and dynamic visibility
for bounds. A render-order getter is therefore not independently required when
the vetted native renderer preserves the SDK drawing contract.

Current-main `Draw()` checks for a missing renderer after updating Core. That
source behavior may support a headless experiment, but it does not provide
separate evaluation and drawing on the same active rendered model, does not
expose the missing drawable state, and was not exercised locally.

Native hit testing is not an equivalent visibility API. Its implementation
orders meshes internally and skips exactly zero opacity, without the reference's
`opacity > 0.01` plus dynamic-visible-bit filter. The reference applies that
filter when measuring visible mesh bounds in
`../my waipu/src/live2dCompanion.js`; hidden meshes must not affect framing or
comic placement. See the [current native hit-testing implementation](https://github.com/EasyLive2D/live2d-py/blob/14ddbabf4584bfda18bcbacc8bd3d983c3ac52ac/Live2D/V3/src/Model.cpp#L872).

The installed Windows extension's PE export table contains only
`PyInit__live2d`. Neither inspected Python wrapper exposes a Core-model capsule
or public raw-model accessor. Reading private object offsets or assuming native
structure layouts is not a supported route to the missing functions.

## Historical local evidence and limits

The pinned wheel historically rendered the explicitly selected Witch and IceGirl
models in the native Qt overlay. Local evidence covers parameter access, the
authored-pose insertion point, transparent framebuffer samples, expression
selection, same-window model switching, and corrected frozen startup. The
validated JSON string loader was exercised with a real model; an invalid-MOC
fixture raised `ValueError` without terminating the process. See
[native rendering evidence](native-rendering.md) for commands and exact results.

Those checks do not establish full controller behavior, all clipping/blending
modes, mixed-DPI handling, capture exclusion in actual recordings, or clean-machine
release acceptance. Current-main and alternative bindings were inspected only;
none was installed or run during this API research.

The package also requires its `FrameworkShaders` data. The previously shaderless
frozen package failed before rendering a frame; a source diagnostic using the
same missing resource directory reproduced `GL_INVALID_VALUE` reported at
`glBindFramebuffer`, with an OpenGL 4.6 compatibility context. Collecting shader
resources fixed that packaging failure. This is separate from missing API hooks.

Physics output weighting is an application-side preparation requirement, not
evidence that runtime gravity/wind setters are needed. The read-only reference's
`src/bodyMotion.js::prepareBodyPhysics` multiplies selected torso output weights
by `0.35`, and `src/live2dCompanion.js::loadPhysicsFile` loads the transformed JSON.
Its migration status is tracked by the owning implementation and
[STATUS.md](../STATUS.md); a binding upgrade alone does not supply this behavior.

## Alternatives reviewed

| Candidate | Evidence | Assessment |
| --- | --- | --- |
| `qinyonghang/Live2D-Python` | Inspected commit `f2cc867c88cf812c42e1770433ec6cf5f47ac5ec`; README documents Python 3.12 and a `cp312-cp312-win_amd64` wheel. Its wrapper exposes expression/motion catalogues, dragging, expression/motion selection, hit tests and draw. No GitHub releases were listed; the queried PyPI `pylive2d` endpoint returned 404. | Does not expose the missing controls; no verified Python 3.11 replacement wheel. |
| `canyueY/pyqt-live2d-bridge` | Inspected commit `e7125d0e453fa9aa05dd014bde2816006d3876dd`; declares PyQt5 and `live2d-py>=0.7.0.4` dependencies. | A higher-level wrapper around the same native dependency, not a new Core interface. |
| Official Cubism Core integration | Official Core reference explicitly addresses wrappers from languages including Python. | Potential supported C-API route, requiring deliberate SDK/license review and a new Python integration; not a drop-in binding upgrade. |

Alternative sources:
[PyLive2D README](https://github.com/qinyonghang/Live2D-Python/blob/f2cc867c88cf812c42e1770433ec6cf5f47ac5ec/README.md),
[PyLive2D wrapper](https://github.com/qinyonghang/Live2D-Python/blob/f2cc867c88cf812c42e1770433ec6cf5f47ac5ec/src/wrapper.cpp),
[PyQt bridge dependencies](https://github.com/canyueY/pyqt-live2d-bridge/blob/e7125d0e453fa9aa05dd014bde2816006d3876dd/pyproject.toml),
and [official Core API reference](https://docs.live2d.com/en/cubism-sdk-manual/cubism-core-api-reference/).
This is the set reviewed, not a claim that every third-party repository was audited.

## Acceptance contract for a replacement or upstream extension

The following are required public behaviors, not claims that these methods exist
today. API names may differ. A candidate must provide documented ownership and
evaluation semantics plus the corresponding evidence before the renderer gate
can close.

1. **Independent motion ownership.** Start, loop, fade, advance, inspect and stop
   idle and action tracks independently on one model. Updating or stopping an
   action must preserve idle progress. Support the reference sequence: restore
   saved parameters, evaluate idle, save idle parameters, then evaluate action.
   Demonstrate overlapping motion and interruption/fade behavior at fixed times.
2. **Parameter and part state.** Read stable IDs, current values, defaults and
   limits; perform bounded writes; detect missing IDs. Provide part opacity
   read/write and any model-opacity state required by supported motion curves,
   or an equivalent documented composition interface. Missing parameters must
   not silently create unintended animation state.
3. **Evaluated drawable snapshots.** Obtain corresponding IDs, current opacity,
   dynamic visibility, vertices and indices after a specific Core
   evaluation. Document array lifetime, model-generation ownership, empty meshes
   and dynamic-flag reset rules. Verify hidden/low-opacity meshes are excluded
   from visible bounds. Preserve SDK draw ordering and offscreen behavior;
   explicit render-order readback is needed only if the replacement owns sorting.
4. **Separate Core evaluation and drawing.** Evaluate the final composed pose
   exactly once, inspect that frame's geometry, then draw it without implicitly
   advancing motion, expressions, physics or Core again. An extra hidden model
   or previous-frame geometry is not evidence that this contract is satisfied.
5. **Qt renderer integration.** Document the framebuffer/viewport contract and
   either expose target state or reliably preserve/discover the current Qt FBO.
   Demonstrate transparency, applicable clipping/blend modes and target resizing
   in the required Windows/OpenGL environment. All GL calls remain on the owning
   GUI context; model replacement and shutdown retire owned resources safely.
6. **Validated input and recoverable failure.** Accept an already validated
   immutable metadata snapshot with an explicit asset root, or an equivalent
   load interface that cannot substitute newly read references. Define failure
   behavior before native calls and use process isolation where native parser
   crashes cannot be contained. Failed candidates must not corrupt the active
   selection. Model generations must fence stale work.
7. **Reproducible Windows delivery.** Supply verified Windows x64/Python 3.11
   compatibility, pinned source/artifact hashes, required shaders/native
   dependencies, and applicable licenses/notices. Repeat meaningful fixture,
   actual-model, packaged-host and clean-machine checks separately. A successful
   source import or stub method list alone does not satisfy delivery acceptance.

The official Core route still requires choosing how Python supplies motion,
physics and rendering behavior above Core. A C-API wrapper by itself does not
provide the full Framework feature set. Amika-authored runtime code remains
Python; an unsupported native-offset bridge or an authored C++ patch is not an
accepted shortcut.

## Licensing and research boundaries

PyPI declares the binding's MIT license. Cubism Core/Framework and model assets
have separate terms; the wheel's binding notice is not proof that all release
obligations are satisfied. Current upstream README still directs source builders
to obtain the SDK from Live2D, and its Framework submodule points to an upstream
fork that also needs provenance review.

The [official SDK download page](https://www.live2d.com/en/sdk/download/native/)
requires agreement to the proprietary and open software licenses and states that
downloading or launching constitutes consent. **No SDK archive was downloaded
and no SDK terms were accepted during this research.** No dependency was changed,
no private model was copied, and the reference application was not run or modified.
An official-Core alternative therefore requires deliberate license review before
acquisition and release review before redistribution.

Research responses and inspected source files are cached only under ignored
`.local/native-audit/upstream-2026-11-13/`. Recheck the release feed, wheel hashes
and public wrappers when a new candidate is proposed; do not treat this dated
audit as a permanent statement about future upstream capabilities.
