# Reference native rendering and audio contracts

Read-only source audit: 2026-11-13. Reference root:
`C:/Users/Lenovo/Desktop/All Projects/my waipu`.
No reference application, test runner, dependency installation, or Git mutation
was performed. The observations below describe source behavior; they do not
establish native visual parity or physical audio acceptance.

## Rendering requirements supported by source

| Contract | Reference evidence | Python migration implication |
| --- | --- | --- |
| Independent idle and action motion ownership | `src/live2dCompanion.js:84` creates an action manager separate from the inherited idle manager. Lines 523-524 and 538-539 start their motions separately; 545-546 stops action only; 587-592 evaluates idle, saves its parameter state, then evaluates action. | A single public start/update/stop manager does not preserve overlapping idle and action behavior. |
| Authored frame composition | `src/live2dCompanion.js:585` loads saved parameters; 588-592 evaluates motion layers; 606 evaluates expressions; 642-643 evaluates physics after authored offsets; 660 evaluates Core. | Preserve the pose insertion point and evaluation order. Existing fine-grained Python frame calls supply part of this foundation. |
| Evaluated visible-mesh bounds | `src/live2dCompanion.js:690` reads drawable opacity, 691 reads the dynamic visibility bit, and 693 reads vertices. The same filters drive live bounds at 916-918 and diagnostics at 1018-1022. | Vertices alone cannot reproduce visible bounds, overlay fitting, and comic placement. Evaluated opacity and visibility readback are required. |
| Core evaluation before geometry measurement | `src/live2dCompanion.js:748`, 755, and 769 evaluate separate wing presets before measuring or restoring state. `vendor/live2d/framework/model/cubismmodel.ts:196` forwards model update to Core and resets drawable dynamic flags. | A Core update folded into rendering does not supply the same independent geometry-evaluation contract. |
| Renderer target and viewport | `src/live2dCompanion.js:979-982` sets MVP, framebuffer/viewport state, then draws. `vendor/live2d/framework/rendering/cubismrenderer_webgl.ts:1514` implements framebuffer binding and viewport setup. | Native Qt framebuffer success remains separate from full Cubism blend/clipping and renderer-state acceptance. |
| Draw order | `vendor/live2d/framework/rendering/cubismrenderer_webgl.ts:901-917` reads Core render orders and sorts drawable/offscreen objects inside the SDK renderer. | The authored application does not directly consume render orders. Their absence as Python getters is a capability fact, not by itself an additional authored-controller blocker when the native SDK owns drawing. |

The pinned `live2d-py==1.0.0` public surface includes parameter limits, part
opacity writes, drawable IDs/vertices/indices, motion/expression catalogues,
matrices, and separate motion/expression/breath/blink/physics calls. Its audited
wrapper does not expose independent manager handles or evaluated drawable
opacity/visibility readback. Standalone Core evaluation and explicit native
renderer-state control also remain gaps. See [Cubism API audit](cubism-api-audit.md).
The installed type stub is incomplete, so stub absence alone is not proof that a
method is unavailable.

Private asset snapshots and isolated renderer children address loading ownership
and failure containment. They do not add these missing animation controls or
prove native visual parity.

## Motion events and missing-ID state

The additional 2026-11-14 read-only audit consulted
`vendor/live2d/framework/model/cubismmodel.ts`, `motion/cubismmotion.ts`,
`motion/cubismmotionqueuemanager.ts`, `motion/acubismmotion.ts` and
`motion/cubismmotionqueueentry.ts`, plus the selected Native Framework sources
inside the existing private SDK ZIP. Missing parameter/part maps start at zero
outside real Core buffers; Framework parameter save/load retains real values.
The inspected PartOpacity motion path addresses parameters. Native production
preserves that default while separate explicit part APIs retain virtual opacity.

UserData uses source declaration order and `(before, through]` time intervals.
The inspected V2 loop reset and endpoint completion ordering are preserved rather
than synthesizing missed-loop events. Explicit cancellation/fade expiry does not
manufacture natural-finished callbacks. Owner-local Python callbacks are delivered
after successful native presentation, with admission, replay and retirement
fences. These Python safety and transport guarantees extend the source API; they
do not establish literal visual/controller parity.

## Browser audio behavior and physical evidence

`src/companion.js:1272-1274` requests `echoCancellation`, `noiseSuppression`, and
`autoGainControl` through `getUserMedia`. The browser supplies these facilities;
the application does not implement its own acoustic echo canceller.
`src/companion.js:449-460` creates the Web Audio playback clock/analyser and routes
playback to the output. Lines 1282-1286 connect microphone input only to the VAD
analyser, avoiding direct microphone feedback into the speakers.

Microphone RMS is calculated at `src/companion.js:1114-1122`. During unsolicited
speech, 1208-1216 permits sustained microphone activity to interrupt playback;
ordinary processing/playback blocks VAD at 1220-1236.
`src/proactiveVoiceGate.js:4` defaults to a 200 ms duration, 1.5 times the VAD
threshold, and a 100 ms maximum sample gap. This is a gate over the browser's
processed microphone signal, not echo cancellation or speech recognition.

`server/tests/proactiveVoiceGate.test.js` supplies numerical RMS samples. Its
"low-level echo" fixture is synthetic and supplies no speaker/microphone
measurement. `docs/conversation-behavior.md:125` and 138 explicitly leave
physical speaker-echo checks manual; `docs/continuous-vision-conversation.md:121`
and 140-142 do the same. `docs/STATUS.md:1037` lists manual speaker-echo checks
among the next actions. No physical AEC acceptance was established by this audit.

The Python Voice Capture DMO and silent WASAPI drain probes are separate
development evidence. Physical acceptance still requires a selected spoken
far-end fixture, intelligible near-end speech, proactive interruption, mute,
device switching, and frozen capture checks with the user present. See
[Native audio](native-audio.md).
