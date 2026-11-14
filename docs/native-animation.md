# Native animation components

Development checkpoint: 2026-11-14 (Asia/Jakarta). The new optional animation
diagnostic composes admitted assets and authored speech/idle/body/face controllers
on one owned Core model. It does not switch setup's normal `live2d-py` renderer
or establish full companion/controller parity.

## Frame contract

`native_animation.py` restores saved idle parameters, evaluates idle, saves its
state, then applies action, actual blink, expressions and bank face, wing
overrides, breath, smoothed mouth, speech/tracking/idle offsets, body follow,
idle torso offsets, bank offsets/reactions, physics and final part overrides.
It evaluates Core once before copying the drawable snapshot. Later components
never enter saved idle parameters. The owning thread advances each timestamp
once; component/native failures retire the controller without publishing a
partial frame.

The insertion order follows the read-only original `src/live2dCompanion.js`
lines 554–660. `authored_animation.py` routes speech emotion through explicitly
admitted expression names, with neutral fallback. Local idle yields to an
available model idle or active bank motion while its fade still updates. Bank
composition uses the last validated enabled switch, without rereading options.
Absent controls are skipped through catalogue-aware adapters. Model-local body
lean helpers exist; production framing, wing/half-body controls and native comic
placement remain to integrate.

## Supported components and boundaries

- `native_motion.py`: bounded linear/Bezier/step curves, independent idle/action
  ownership, Model EyeBlink/LipSync/Opacity channels, part/model frame values,
  cancellation and outgoing fades. Metadata `Loop` does not choose runtime
  looping. The animation controller selects V2 endpoint correction and loop
  fade ordering; the original parameter-only API retains its repeat default.
  Read-only ownership/completion queries include outgoing fades without sampling
  or advancing a clock. Explicit notification delivery parses opaque UserData
  and preserves source declaration order and `(before, through]` intervals.
  Began and natural/loop completion records follow the inspected Framework V2
  ordering, including endpoint quirks; cancellation does not invent natural
  completion. Composition never invokes callbacks. The controller requires the
  pending successful frame to be dispatched before advancing again.
- The inspected Web and Native Framework `PartOpacity` paths write parameter
  IDs, so the default preserves that behavior. Explicit `parts` mode writes
  admitted Core parts. Model opacity multiplies foreground GL alpha without
  changing clipping-mask generation. These corrected rendering channels do not
  establish literal reference visual parity: the original renderer did not
  consume Model opacity, and its PartOpacity path did not write part buffers.
- `native_expression.py`: immutable exp3 Add/Multiply/Overwrite components,
  reference target clamping and queued overwrite-base ordering, bounded fades,
  owner-token replacement/cancellation and fresh frame bases. Missing IDs reject
  by default. Production explicitly admits selected missing expression/motion
  IDs into separate virtual state; the older diagnostic can still opt into skip
  behavior. Named assets feed the authored emotion router;
  manual costume names remain outside the emotion vocabulary.
- `native_physics.py`: bounded physics3 rigs, particle dynamics, range-midpoint
  normalization, reflection, float32 parameter caches, sequential inter-rig
  propagation and fixed-step interpolation. Failures preserve prior controller
  state. FPS must be zero or 1–120; delta/work budgets are bounded. The inspected
  reference leaves X/Y output scale zero and updates rotated coordinates
  sequentially; this compatibility profile preserves those details. Runtime
  gravity/wind defaults are separate from retained metadata forces.
  Explicit `stabilize(base_values)` primes particles, raw output history and
  interpolation atomically. The original application never invokes stabilization,
  so the diagnostic also leaves it opt-in. Missing physics targets remain
  rejected because they lack real normalization bounds. Degenerate zero force
  and full visual parity remain open.

`native_virtual.py` stores explicitly registered missing parameter/part IDs as
finite float32 values, initially zero, without invented physical bounds or
opacity clamps. Native Core counts and strict real-only APIs remain unchanged.
Complete combined frame admission and revision checks precede native writes;
virtual state persists separately from Framework saved idle parameters. Authored
capabilities, framing and physics consume only the real catalogue.

Motion notification tuples carry private owner/revision proofs. Dispatch rejects
replay, altered metadata, foreign threads and reentrancy, and returns bounded
failure codes. Production dispatches only after the exact evaluated frame paints
successfully. Callback retirement/replacement prevents publication through the
old owner. Pending batches contain at most 256 notices and 63 KiB of canonical
event data; transport applies its own complete 64 KiB envelope bound.

## Authored controllers and playback boundary

- `speech_motion.py` preserves six gestures, thirteen emotion profiles, 20 ms
  RMS/95th-percentile rhythm analysis, 120 Hz smoothing, head gain 3.5/body gain 3,
  same-speech gesture tails and cancellation that preserves other owners.
- `idle_motion.py` retains fifteen local clips, randomized weighted scheduling,
  speech suppression and delayed resume. `synthetic_tracking.py` retains the
  original simplex convention, correlated axes, smoothed gaze and 0.3 speaking
  attenuation. Runtime randomness is independent; diagnostics inject fixed seeds.
  Selected authored bank idle clips join the fifteen local clips, matching the
  reference's combined idle pool; bank admission does not replace local idle.
- `authored_parameters.py` and `body_motion.py` resolve real catalogue controls,
  exclude physics-owned outputs, apply span-scaled offsets, and retain head follow,
  exponential torso smoothing and default-centered limits. Idle torso additions
  run separately after body follow. Body-lean matrices are immutable float32 tuples.
- `face_motion.py` preserves the blink state machine, weighted sinusoidal breath
  and mouth smoothing with default rate 14. These controllers keep history outside
  the saved idle base and never call Core themselves.
- `bank_motion.py`, `emotion_banks.py`, and `expression_map.py` admit explicitly
  supplied bounded documents, immutable compiled curves and selected expressions.
  They retain cue identity/selection, face/blink multiplication, speech blend,
  reactions, authored bank idle and comic cooldown/alpha state. Explicit bank
  filesystem admission and native SVG rendering are described in
  [production avatar integration](native-production.md). No bank is
  automatically imported from either reference or existing user storage.
- `authored_motion_tracks.py` supplies an explicit native lifecycle adapter for
  recorded idle/talking controls: looping, 0.45 idle fade-in, 0.3/0.4 talking fades,
  loop fade-in disabled, outgoing-tail completion and owned cancellation. The
  reference defines recorded talking start/stop helpers without current callers;
  automatically requesting them from native speaking state is an explicit adapter
  choice, not evidence that the original application currently does so.
- `playback_motion.py` binds one actual `PlaybackClock` object, its full token and
  a model session. Cues remain pending until the sink consumes a voice frame after
  leading silence. Speech position follows consumed PCM and excludes both pauses.
  Completion consumes the player's external drain acknowledgment; the bridge
  never creates an acknowledgment. Successful same-speech segments retain gesture
  tails; call `finish` before beginning the next segment. Stale generations, mute,
  foreign clocks and retired model sessions cannot revive or cancel a new owner.
  Only after accepted completion may supplied wall time advance an unvoiced tail.

The bridge has deterministic clock/controller fixtures and a combined native-frame
fixture. The production relay sends full consumed-PCM snapshots through bounded
native commands, preserving identity, sequence, model-session and cancellation
fences. Streamed playback and physical speaker/microphone acceptance remain open.
GUI frame delta and consumed speech time are separate, so frozen device progress
does not stop breath or Core frames.

Python modules were independently authored while consulting the public formats
and read-only Framework behavior. Live2D-derived algorithms retain the provenance
and software-agreement boundary described in `THIRD_PARTY_NOTICES.md`; a language
port does not approve release redistribution.

## Selected-asset diagnostic

`--animate` is accepted only with the explicit official-Core renderer probe.
Animation files must occur in the pinned selected snapshot. At most 64 declared
animation references, 8 MiB per JSON and 32 MiB aggregate are admitted. No other
model bank, installation or user state is discovered. This diagnostic stages
before Core catalogue discovery, so it applies the existing 0.35 torso-output
transform to an owned in-memory copy after the actual catalogue is available.
Already-preprocessed leases retain their weights. Source/snapshot bytes remain
unchanged; the result reports three selected body parameters for Witch and zero
for IceGirl.

The child evaluates 61 deterministic timestamps from 0 to 1 second at 60 Hz.
It retains samples at generations 1/31/61; Qt repaint and framebuffer capture
reuse those immutable snapshots and do not advance physics or Core. Three
rendered samples and aggregate counters leave the worker after native close
proof. Parent admission requires the requested animation evidence; an ordinary
render report cannot stand in for it. Existing deadline, cancellation, Job
Object, snapshot/DLL/shader pin and confirmed child-exit boundaries remain.

IceGirl admits its three motions, twenty expressions and thirty-seven physics
settings. The diagnostic starts its first idle/action motion and routes the
scripted emotion to its mapped expression when available; admission does not prove every action's
visual behavior. At that checkpoint, Witch's selected model declared no motions/expressions, so the
diagnostic reports two synthetic pose tracks and its thirty-three real physics
settings. Both models also receive one explicitly scripted rhythm cue, actual
blink/breath/mouth and authored pose composition. Reports retain
`authored_bank_loaded: false` and `device_playback_coupled: false`; scripted cues
are not device acknowledgments. This diagnostic does not discover Witch's
external animation bank or request the optional recorded talking lifecycle.

The later [production expression import](native-production.md) admits the current
Witch metadata's eighteen expressions against an explicitly selected bank. Its
actual source/frozen checks are recorded separately in `STATUS.md`.

Actual authored Witch motion/breath/physics exposed Core drawable opacity
`1.0000007152557373`, six float32 ULP above one. A contained 61-frame raw-opacity
scan observed no larger value. Copied snapshots normalize only excursions within
`8 * 2**-23` of [0,1]. Boundary/next-float32/nonfinite checks preserve rejection
and untouched native storage. This guard reflects observed pinned-Core roundoff;
the Core header does not promise an exact opacity epsilon. The prior one-ULP
guard and initial rejected diagnostic are retained as historical evidence.

## Reproduce

Use new output paths inside this repository's `.local` and an explicitly
selected local model. Core and model assets remain external. The diagnostic
requires the selected Standard shader directory in `.local`; the ordinary
renderer already bundles the same seven shader bytes from its wheel's
FrameworkShaders. No additional selected SDK copy is collected.

```powershell
$coreDll = '.local/native-core-sdk/5-r.5/Core/dll/windows/x86_64/Live2DCubismCore.dll'
$coreHash = 'd883c00d114fdf6cef61f439feb23e02d000fdf683e092803010470b80dfaf09'
$shaderDir = '.local/native-core-sdk/5-r.5/Framework/src/Rendering/OpenGL/Shaders/Standard'
.\.venv\Scripts\python.exe scripts/probe_native_gl.py --animate --model '<selected model3.json>' --dll $coreDll --sha256 $coreHash --shaders $shaderDir --data-dir .local/animation-new-data --report .local/animation-new.json --screenshot .local/animation-new.png
.\dist\Amika\Amika.exe --native-core-render-probe --animate --avatar '<selected model3.json>' --core-dll $coreDll --core-sha256 $coreHash --shader-dir $shaderDir --data-dir .local/animation-frozen-new-data --report .local/animation-frozen-new.json
.\.venv\Scripts\python.exe -m pytest -q --basetemp=.local/pytest-animation-new
.\.venv\Scripts\python.exe -m ruff check src tests scripts
```

Saved results, full regression totals and frozen checks belong in `STATUS.md`.
`full_animation_parity`, physical capture and mixed-DPI flags remain false.
Physical audio remains preparation-only; no microphone or spoken playback is
part of these checks. Production-route evidence is recorded separately in
`STATUS.md`; long-running behavior, real device transitions and clean-Windows
release acceptance remain separate.

The later [Witch frame diagnostic](native-frames.md) uses actual native playback
events with an acknowledged consumed-PCM fixture, one seeded production overlay
and complete same-generation frame witnesses. It includes source/frozen pixel
comparison and fractional Qt scaling without claiming browser or hardware parity.
