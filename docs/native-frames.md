# Deterministic native Witch frames

`frame_probe.py` owns one explicit model, one Qt window and one seeded animation
clock. Preparation and source/bank admission finish before diagnostic GUI startup.
Every intermediate tick at 60 Hz evaluates exactly once and must paint before
the next tick. Eighteen checkpoints cover expression fade, leading pause, voice,
stalled consumed PCM, resumed voice, final pause without drain, external drain,
gesture tails, mute and full/half controls. The half checkpoint also resizes the
logical viewport from 420x620 to 521x713.

The fixture uses the existing `PlaybackClock` and validated native playback
events: 16,000 voiced frames at 16 kHz and 200 ms before/after pauses. Only its
external drain acknowledgment releases played ownership. No provider, sink,
microphone or normal user settings are opened.

Each checkpoint records complete parameter/part and drawable hashes, the exact
paint projection, framing metadata, SVG layout and whole-frame RGBA. Buffered
and eager drawables must have identical native contents and rendered pixels at
the same generation. Framebuffer capture must preserve both Core generation and
authored evaluation count. Transparent background and visible model pixels are
required. PNG/report publication occurs after native disposal and uses exclusive
new files under pinned repository `.local` ancestry. A failed native disposal
retains snapshot/bank pins until owned cleanup or process exit.

`frame_scenarios.compare_frame_reports` admits bounded JSON, ordered scenario
labels/ticks, complete required hashes, projections, comics and framing. Its
bounded mismatch output contains field paths and fixed reason codes. Locally
produced source/frozen evidence also compares every complete frame record.
Matching records demonstrate deterministic native reproduction; they do not
establish literal browser pixel parity or physical audio acceptance.

## Clock and projection fixes

`CoreFrameDriver` uses the reference 50 ms maximum animation delta after a GUI
stall. The first tick evaluates with zero delta, unchanged clock values do not
evaluate, and subsequent normal ticks resume without carrying missed time.
Elapsed wall time remains uncapped for playback sampling. Only device-owner
PCM snapshots advance speech or release playback ownership.

`AnimationFrame.speech_time` retains the admitted speech/bank clock. Comic trigger
and expiry use that same clock. Comic alpha still follows the reference 0.18 s
fade using frame delta; layout may follow the moving head while speech stalls.
Mute clears the active cue immediately and allows the visible effect to fade.
SVG painting reprojects the current immutable comic layout through the exact
Core matrix computed from rounded framebuffer dimensions. Repainting never
resamples options or advances the timeline.

The read-only browser reference uses shared global `audioCtx.currentTime` for
banks/comics. That clock is distinct from native consumed-PCM time and need not
freeze with a stalled voice position. The native shared clock follows the
accepted playback ownership contract. Native manual `neutral`, `netral` and null
commands now match the reference: they clear current and outgoing expression
entries immediately. The declared `neutral` asset stays in the imported
catalogue for bank data and raw expression composition. A manual neutral command
clears regardless of asset availability. ACK evidence is followed by a later
evaluated/painted `cleared` state; selecting the command does not itself evaluate
Core or acknowledge playback.

## Witch render requirements

The selected MOC is byte-identical to original Witch. Its owned headless Core
audit found 617 drawables: 558 normal, 10 additive and 49 multiply; all use the
normal alpha mode. Sixty drawables use clipping, including six inverted masks,
across nineteen distinct mask groups. It has zero offscreens and no unsupported
packed blend modes. The existing native renderer covers these requirements;
enhanced blend modes and offscreens retain explicit rejection for other models.
One drawable has a nondefault screen color at the audited default frame.
Color/opacity values may change during animation. Headless mode admission is
separate from the serial source/frozen rendered-frame evidence in `STATUS.md`.

## Reproduce with explicit selections

Use absolute model/bank paths and fresh, separate data/output directories. The
source diagnostic accepts a seed in 0..4294967295 and timeout in 5..300 seconds.
Private assets and selected SDK files remain outside distributable builds.

```powershell
$coreDll = '.local/native-core-sdk/5-r.5/Core/dll/windows/x86_64/Live2DCubismCore.dll'
$coreHash = 'd883c00d114fdf6cef61f439feb23e02d000fdf683e092803010470b80dfaf09'
$shaders = '.local/native-core-sdk/5-r.5/Framework/src/Rendering/OpenGL/Shaders/Standard'
$model = '<absolute explicitly selected Witch model3.json>'
$bank = '<absolute explicitly selected Witch animation bank>'
.\.venv\Scripts\python.exe scripts/probe_avatar_frames.py --model $model --dll $coreDll --sha256 $coreHash --shaders $shaders --bank-dir $bank --data-dir .local/frame-source-new-data --output .local/frame-source-new --seed 721 --timeout 90
.\dist\Amika\Amika.exe --avatar-frame-probe --avatar $model --renderer native-core --core-dll $coreDll --core-sha256 $coreHash --shader-dir $shaders --bank-dir $bank --data-dir .local/frame-frozen-new-data --frame-output .local/frame-frozen-new --frame-seed 721 --frame-timeout 90
.\.venv\Scripts\python.exe -m pytest tests/test_avatar_frame_probe.py tests/test_avatar_frame_probe_cli.py tests/test_avatar_frame_scenarios.py tests/test_avatar_frame_composition.py tests/test_avatar_comic_clock.py -q --basetemp=.local/pytest-frames-new
.\.venv\Scripts\python.exe -m ruff check src tests scripts
```

Run actual native diagnostics serially. Setting `QT_SCALE_FACTOR=1.25` exercises
fractional Qt framebuffer rounding on the current monitor; it does not establish
mixed-DPI or multi-monitor hardware acceptance. Measured native results, private
fixture provenance, memory failures and final regression totals are in `STATUS.md`.
