# OpenAmika renderer reference audit

Read-only inspection: **2026-11-14 (Asia/Jakarta)**. Reference:
`<openamika-ref>`. No application or reference module was run/imported, no
dependencies were installed, and no reference files or Git state were changed.
Settings, credentials, existing user state and model assets were not inspected.
Only this audit document was added to the Python repository.

## Architecture found

OpenAmika has Python services and a browser interface. It does not provide a
native Python Cubism renderer or a local Windows Cubism Core DLL in the inspected
renderer integration.

- `speech/api.py:147` creates a FastAPI application; lines 165-168 serve the `ui/`
  directory as static browser resources. Its `/api/avatar/models` family supplies
  model registries, banks and assets to the page (`speech/api.py:1492` onward).
- `launch.py:1356` defines a page opener using `webbrowser.open`. It opens the UI
  after the speech gateway becomes ready. Python supplies services; JavaScript
  and WebGL render the avatar in the browser.
- `ui/use.html:198-203` loads Cubism Core for Web, PixiJS legacy, the Cubism 4
  pixi-live2d-display build, and OpenAmika's own UI/renderer scripts.
- `ui/live2d-engine.js:84-92` creates a transparent Pixi application with browser
  `devicePixelRatio`/`autoDensity`. Lines 112-139 select `PIXI.live2d.Live2DModel`
  and load the selected `model3.json` through that wrapper.

The repository notices identify **PixiJS 6.5.8**, **pixi-live2d-display 0.4.0
(Cubism 4 build)**, and **Live2D Cubism Core for Web**. The wrapper build name
does not prove the exact Core binary version or compatibility with every
selected MOC3; no model was loaded in this audit.

## What it supplies, and what it does not establish

| Required contract | OpenAmika evidence | Migration conclusion |
| --- | --- | --- |
| Independent overlapping idle/action motion ownership | `ui/live2d-engine.js:503` retrieves one `internalModel.motionManager`; `playMotionByName` sends both classes of motion through it. `startMotionLoop` at 552 stops the idle loop, while the idle loop at 571 skips during emotion audio. | These are alternating loops using one manager. They do not preserve `../my waipu/src/live2dCompanion.js`'s separate idle/action managers and evaluation order. A `CubismMotionManager` class declaration exists inside the browser bundle; its presence alone does not mean the OpenAmika application uses independent tracks or exposes a supported Python API. |
| Evaluated drawable opacity and dynamic visibility | The bundled `ui/vendor/cubism4.min.js` contains methods named `getDrawableOpacity` and `getDrawableDynamicFlagIsVisible`, reading Core drawable arrays. The authored engine contains no corresponding evaluated-visible-mesh measurement. Its bubble anchors use transformed model width/height and configured head fractions (`ui/live2d-engine.js:1153-1190`). | The JavaScript wrapper has the underlying browser-side readback, but OpenAmika does not demonstrate the original same-frame visible bounds/wing-fitting contract. The Python binding remains unchanged. |
| Part-opacity readback | The browser bundle contains `getPartOpacityByIndex`; Core for Web contains part opacity accessors. | Browser-side availability is useful API reference. It adds no public getter to the installed `live2d-py` extension. |
| Core evaluation before measurement/drawing | The browser wrapper emits `beforeModelUpdate`, then invokes Core model update and restores saved parameters. OpenAmika installs a pre-update overlay hook (`ui/live2d-engine.js:147-149`, 778-838). Its lip-sync patch also reaches `coreModel._model` and calls `update()` near render time (`ui/live2d-engine.js:346-391`). | This demonstrates browser frame insertion points and wrapper internals, not a supported native Python evaluator or proof that the model is evaluated exactly once before measurement and drawing. Private wrapper fields and patched render/setter methods must not become native binding shortcuts. |
| Renderer framebuffer/viewport target | The browser bundle contains `setRenderState` and `drawModel`; Pixi controls its WebGL renderer. | These are JavaScript/WebGL APIs. They cannot be called through Python's current native model object and do not prove Qt framebuffer, clipping/blend, capture-exclusion or driver-recovery parity. |
| Additional parameter overlays | OpenAmika applies expression and manually sampled motion parameter tracks in `beforeModelUpdate`. Its loading-motion comment states that using the single motion manager would replace idle (`ui/live2d-engine.js:841-845`). | Preserve the intended overlay insertion point and model-specific data as behavioral reference. Manually sampled parameter tracks are not equivalent to independent Cubism motion managers with original fading/stopping semantics. |

The stronger original contract remains documented in
[reference-native-contracts.md](reference-native-contracts.md). OpenAmika's
browser library confirms that these Cubism capabilities exist in the Web SDK;
it does not resolve their absence from the native Python binding.

### Static library evidence

Files were read as bytes/text only. No JavaScript was executed.

| File | Size | SHA256 |
| --- | --- | --- |
| `<openamika-ref>/ui/vendor/cubism4.min.js` | 119,922 bytes | `af1267e6d52759b245766c578d905bfa025b532d5c3cc727c370957c4409e21b` |
| `<openamika-ref>/ui/vendor/live2dcubismcore.min.js` | 207,155 bytes | `25ae938cb4fe282ce189b357bcc97e603d1e1f7ec78bf04150d401c23cdc792f` |

Method-name/declaration observations establish static availability in those
JavaScript files. They do not establish a callable native ABI, public top-level
exports for every embedded framework class, successful rendering, or license
acceptance.

## Useful contracts to port to Python

1. Keep model-specific mouth parameter names and bank data separate from
   rendering. `loadModelData` reads motion/expression assets, an idle bank, emotion
   banks and configuration (`ui/live2d-engine.js:119-166`). The Python registry
   preserves additional bank configuration and supplies named-motion fallbacks
   (`speech/api.py:1522-1550`). These are data/behavior references; existing user
   bank files were not imported or inspected.
2. Preserve cancellation epochs for audio decoding, source callbacks and final
   pauses. `playEpoch`/`pauseTimer` fence stale work; `flush()` retires the chain,
   suppresses interrupted chunk acknowledgments and clears queued playback
   (`ui/live2d-engine.js:675-764`). Implement this with native turn/speech/segment
   identities and actual playback acknowledgment rather than browser callbacks.
3. Bind emotion changes to the actual start of the acknowledged speech segment.
   OpenAmika's comments describe that intent, but its implementation invokes
   `handleEmotionChange` and `onChunkStart` **before** awaiting `decodeAudioData`;
   `src.start(0)` follows later (`ui/live2d-engine.js:726-756`). `ui/use.js:91-114`
   sends `tts_playing`/`tts_finished` from these callbacks. This timing does not
   prove device-clock synchronization and should not weaken Amika Python's
   playback-start/drain contract.
4. Apply authored parameter overlays at the preserved frame-composition point
   and avoid additive accumulation between frames. The browser implementation's
   documented ordering is useful, but the original migration reference owns the
   exact animation semantics and regression scenarios.

OpenAmika's FastAPI/static-file/WebSocket transport and browser localStorage
remain reference infrastructure. The accepted native migration uses Python
commands/events, explicit application paths, DPAPI and PySide6 UI instead.

## Licensing and accepted implementation boundary

`<openamika-ref>/THIRD_PARTY_NOTICES.md:10-17` distinguishes MIT Pixi/wrapper code
from **proprietary Cubism Core for Web** and points to Live2D's Core and SDK
release terms. OpenAmika's MIT application license does not grant blanket rights
over Core, avatars, voices or art. This audit copied no SDK/model assets and
accepted no terms.

The latest repository instructions retain Python-authored runtime/native UI and
prohibit a web-view renderer. Therefore the current path is to use OpenAmika as
read-only API and behavioral reference while obtaining a vetted public native
binding or reviewed official Windows Core integration. The Web SDK is not a
drop-in native DLL: loading a `.js` file from Python does not add its methods to
`live2d-py`.

A future explicitly accepted JavaScript renderer architecture would require a
real browser/WebGL host, a narrow command bridge, isolated resource ownership,
new packaging and Qt integration checks, and license review. That would be a
separate architecture decision rather than copying OpenAmika's whole application.
No such runtime implementation or acceptance is claimed here.
