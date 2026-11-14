# Local Cubism Web SDK provenance

Checked: 2026-11-14 (Asia/Jakarta). This is a read-only source/header/hash audit.
Neither reference application nor its JavaScript was executed. No dependencies,
SDKs, models or assets were installed, copied or downloaded; no terms were accepted.

The latest repository instructions retain Python-authored runtime code and a
native PySide6 renderer. The browser assets below are comparison evidence, not an
approved runtime replacement or an exception to that architecture.

## Bundled browser components

| Reference asset | Verified identity | SHA256 |
| --- | --- | --- |
| `D:/OpenAmika/ui/vendor/pixi-legacy.min.js` | PixiJS legacy **6.5.8**, header compiled 2022-10-23; 491,460 bytes | `1714eac75755fc617d0e954c633b9813407d391fb0c1ea157d799258cf4fcabd` |
| `D:/OpenAmika/ui/vendor/cubism4.min.js` | **pixi-live2d-display 0.4.0**, Cubism 4 browser build; 119,922 bytes. Bundle exports `VERSION="0.4.0"`; repository notices identify the package. | `af1267e6d52759b245766c578d905bfa025b532d5c3cc727c370957c4409e21b` |
| `D:/OpenAmika/ui/vendor/live2dcubismcore.min.js` | Live2D Cubism Core for Web; 207,155 bytes. Header identifies Live2D copyright and Redistributable Code, but no precise Core release version. | `25ae938cb4fe282ce189b357bcc97e603d1e1f7ec78bf04150d401c23cdc792f` |
| `C:/Users/Lenovo/Desktop/All Projects/my waipu/public/vendor/live2d/live2dcubismcore.min.js` | Another local Core for Web artifact; 228,042 bytes, with the same licensing header but different bytes. Exact Core release version was not executed or established. | `8741f739779b5d5210872bd3d7d99f0f1e56e6c87409e7d26d6bb4b80aa1ef47` |

The `0.4.0` wrapper version and the word `Cubism4` do not identify the precise
Core release or establish compatibility with every model. Core's public version
query delegates to `csmGetVersion`; this audit deliberately did not call it.
The reference Web Framework startup reads that query and formats its major,
minor and patch fields in
[live2dcubismframework.ts](</C:/Users/Lenovo/Desktop/All Projects/my waipu/vendor/live2d/framework/live2dcubismframework.ts:100>).

OpenAmika's page loads Core, PixiJS, then the wrapper in that order at
[use.html](</D:/OpenAmika/ui/use.html:198>). The ready-to-load files are browser
JavaScript libraries. `cubism4.min.js` combines the Pixi adapter and Web Framework
classes; it is not the official standalone Framework source distribution, a
CPython extension, or a native Cubism Core DLL.

The other reference retains official Web Framework TypeScript sources under
`vendor/live2d/framework/`. Its `public/vendor/live2d/` contains Core, a license
notice and shaders; this audit did not find a standalone compiled Framework
bundle there. A filename/header match is insufficient to substitute either
Core artifact for the other.

## API comparison evidence

Static inspection of OpenAmika's browser wrapper finds exported
`CubismMotionManager`, `CubismModel`, and `CubismRenderer_WebGL` classes, plus
`getDrawableOpacity`, `getDrawableDynamicFlagIsVisible`, `getPartOpacityByIndex`,
`getDrawableRenderOrders`, `setRenderState`, and `drawModel` methods. These are
browser-side availability observations, not tested frame semantics.

The class export claim is based on explicit final bundle assignments:
`t.CubismMotionManager=class extends st`, `t.CubismModel=D`, and
`t.CubismRenderer_WebGL=Wt`. The UMD browser branch supplies `PIXI.live2d` as
that factory's `t` export object; its CommonJS branch supplies `exports`.
These three classes therefore have application-accessible browser/module
exports, rather than merely declarations hidden inside the bundle. Individual
method availability is static class-source evidence; no objects were constructed
or methods invoked.

The official reference sources show the corresponding contracts directly:

- [CubismModel.update](</C:/Users/Lenovo/Desktop/All Projects/my waipu/vendor/live2d/framework/model/cubismmodel.ts:196>) evaluates the Core model separately from drawing.
- [Part-opacity readback](</C:/Users/Lenovo/Desktop/All Projects/my waipu/vendor/live2d/framework/model/cubismmodel.ts:577>) exposes current part state.
- [Drawable opacity](</C:/Users/Lenovo/Desktop/All Projects/my waipu/vendor/live2d/framework/model/cubismmodel.ts:1107>) and [dynamic visibility](</C:/Users/Lenovo/Desktop/All Projects/my waipu/vendor/live2d/framework/model/cubismmodel.ts:1341>) expose evaluated drawable state.
- [Renderer target state](</C:/Users/Lenovo/Desktop/All Projects/my waipu/vendor/live2d/framework/rendering/cubismrenderer_webgl.ts:1514>) accepts the WebGL framebuffer and viewport.

OpenAmika's existing internal model owns one primary wrapper motion manager.
The presence of an exported manager class does not prove that its application
already uses independent idle/action tracks or preserves Amika's full evaluation
order. Root's renderer-reference audit records application behavior separately.

These APIs explain why the browser reference can access controls absent from the
pinned Python binding. They do not make the JS assets importable as native Python
APIs, and no native Cubism/Live2D DLL was found by the scoped filename search in
`D:/OpenAmika`.

## Licensing evidence

[OpenAmika's notices](</D:/OpenAmika/THIRD_PARTY_NOTICES.md:11>) identify PixiJS
6.5.8 and pixi-live2d-display 0.4.0 as MIT. Its
[application license](</D:/OpenAmika/LICENSE:5>) grants use/copy/modification under
MIT and requires:

> The above copyright notice and this permission notice shall be included in all
> copies or substantial portions of the Software.

OpenAmika's MIT application license does not relicense the bundled Core. Core's
own header states:

> This file is licensed pursuant to the license agreement below.
> This file corresponds to the "Redistributable Code" in the agreement.

It links the [Live2D Proprietary Software License Agreement](https://www.live2d.com/eula/live2d-proprietary-software-license-agreement_en.html).
The local [Core notice](</C:/Users/Lenovo/Desktop/All Projects/my waipu/public/vendor/live2d/CORE-LICENSE.md:1>) likewise identifies the proprietary license.
"Redistributable Code" is the file's contractual category; it is not evidence
that redistribution is unconditional or that Amika's distribution review passed.

The local [Web Framework notice](</C:/Users/Lenovo/Desktop/All Projects/my waipu/vendor/live2d/FRAMEWORK-LICENSE.md:25>) identifies Cubism Components under the
[Live2D Open Software License](https://www.live2d.com/eula/live2d-open-software-license-agreement_en.html), rather than describing all Framework/Core code as MIT. Its English release-license condition states:

> *All business* users must obtain a Cubism SDK Release License. "Business" means
> an entity with the annual gross revenue more than ten million (10,000,000) JPY
> for the most recent fiscal year.

OpenAmika's notices separately say to read the SDK release license before
publishing and that applicability depends on the publisher and product. This
audit made no determination about the user's business classification, no
license acceptance, and no blanket requirement to stop read-only inspection.
The local notices link agreements rather than reproducing every operative term;
they do not establish the complete rules for a new development or release build.

Model/voice licenses remain separate. OpenAmika's notices say its named character
assets download only after accepting their own license. No such assets, user
state, credentials or downloaded weights were inspected in this audit.

## Implications for the native Python migration

Use these sources to specify the required same-model motion, opacity, Core-update
and renderer-target behavior for a reviewed Python/native integration. The
current `live2d-py` limitation remains unchanged: none of the browser artifacts
adds a public method to its installed extension.

A Python-compatible path still requires either a supported binding exposing the
missing contract or a deliberately reviewed official Native Core integration
with Python controllers and native rendering. Core for Web cannot be treated as
that native library. Source availability, MIT wrapper notices and a successful
browser app do not establish native/Python feasibility or full animation parity.

Any future selected SDK must have its precise artifact identity, required APIs,
same-model behavioral evidence and distribution notices reviewed together.
Private models and unapproved Core artifacts remain outside Git and release
assets. Under the current instructions, this audit does not propose embedding
OpenAmika's UI, HTTP server, Pixi runtime or a web-view renderer.

Reproduce the static identity check without executing SDK code:

```powershell
Get-FileHash -Algorithm SHA256 -LiteralPath 'D:/OpenAmika/ui/vendor/pixi-legacy.min.js', 'D:/OpenAmika/ui/vendor/cubism4.min.js', 'D:/OpenAmika/ui/vendor/live2dcubismcore.min.js'
```
