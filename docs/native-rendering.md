# Native rendering feasibility

Current character scope is Witch only. IceGirl and other character models are
retired. Their measurements and report paths below are historical evidence;
ongoing rendering, animation, reload/recovery and release acceptance focus on
Witch. No historical frame count or cleanup result implies current support.

## Candidate and provenance

The prototype uses **live2d-py 1.0.0**, the non-official binding by Arkueid,
from [PyPI](https://pypi.org/project/live2d-py/1.0.0/) and
[upstream tag v1.0.0](https://github.com/Arkueid/live2d-py/tree/35f686412470ea25718fa9c76ee4f1809f6a8506).
The tag resolves to `35f686412470ea25718fa9c76ee4f1809f6a8506`.
The `cp311-abi3-win_amd64` wheel has SHA256
`5489e08b77c0b97584bc5346b58d6877db23a9ba94c83665a450ed8a5d6d6c8d`.
The actual installed extension imports on CPython 3.11 x64 and reports Cubism
Native SDK `5-r.5`. This is a development candidate pin, not distribution approval.

The wheel's binding metadata declares MIT and includes the Arkueid MIT notice.
Cubism Core and Framework have separate Live2D terms. The upstream README says
they are omitted from the source repository and must be obtained from Live2D
for source builds. The wheel contains native SDK implementation, but its supplied
license directory only includes the binding MIT notice. SDK provenance, required
Core/Framework notices, and applicable release licensing still need review before
redistribution. Witch model rights require their own review; historical rights
for the retired character models never authorize bundling Witch.

## API audit

The installed extension exposes model parameters and limits, part opacity,
drawable IDs/vertices/indices, motion/expression catalogues, matrices, and separate
`LoadParameters`, `UpdateMotion`, `SaveParameters`, `UpdateBlink`,
`UpdateExpression`, `UpdateBreath`, and `UpdatePhysics` calls.
The tagged C++ `Model::Draw()` calls Core `Update()` before native `DrawModel()`.

The prototype deliberately avoids the monolithic `Update()`. Its frame order is
saved idle state → motion → save idle state → blink → expression → breath →
Python-composed lip/head/body parameters → physics → Core update/draw. This leaves
the required authored pose insertion point available and prevents an extra native
update from overwriting it. Parameters clamp to model limits, missing parameters
are ignored, and suspension deltas are bounded.

The full renderer port remains gated by these gaps in the public binding:

- Only one motion manager is exposed; the reference has separate idle and action
  managers that overlap and stop independently.
- Evaluated drawable opacity and dynamic visibility flags are not exposed;
  the reference uses them for visible-mesh bounds and comic placement. SDK-owned
  draw-order sorting does not require an authored render-order getter.
- Explicit native renderer framebuffer state is not exposed. Qt FBO rendering
  works in this probe, but this is insufficient to
  establish every Cubism 5 blend/clipping mode or reference physics controls.
- Standalone Core evaluation is folded into `Draw()`, limiting geometry queries
  before rendering. A small vetted binding extension or compatible alternative
  needs to resolve these before full controller parity is accepted.

The continuation audit inspected the installed Windows extension's PE exports:
only `PyInit__live2d` is exported. Its public Python wrappers expose no raw Core
model pointer or capsule. `ctypes` cannot obtain the missing Core APIs from this
wheel through a supported interface. Private object offsets are not an accepted
workaround. The next binding candidate needs an upstream-supported API exposing
these controls, or a separately licensed official Core library with a Python
integration. Amika-authored runtime code remains Python.

Physics weighting is a **load-time port requirement**, not proof that runtime
physics-options APIs are necessary. The current reference calls `prepareBodyPhysics`
before `loadPhysics`; it multiplies selected torso output weights by 0.35.
A Python port can prepare validated private model/physics data in owned temporary
storage without modifying the selected source. It must preserve that transform;
globally scaling the final parameter output is not equivalent for coupled rigs.
This preprocessing is implemented in `amika.avatar.physics`. Production loading
applies the transform inside a private full-asset snapshot, rewrites model metadata
to flat relative references, and retains the snapshot through child SDK retirement.
The earlier derived-physics-only helper remains a feasibility API. External absolute
references remain rejected.

The prototype now loads the validated immutable JSON snapshot through public
`LoadFromJsonString`, with an explicit UTF-8 asset root. The wheel exposes this
method although its type stub omits it. Its version check raises `ValueError`
on invalid MOC data instead of the path loader's `std::abort`. A native invalid-MOC
fixture confirmed the exception and normal process exit. Metadata changes after
validation cannot substitute new references; legacy top-level `model` paths and
nonfinite JSON values are rejected. `NativeModelPreflight` now checks native
loading, MOC consistency, and parameter catalogues in an owned spawn process
without Qt, OpenGL, or texture decoding. A crashed or cancelled child cannot
publish readiness; success requires cleanup and confirmed exit. This isolates
the headless check. Production loading now stages source assets before a second
headless check and final renderer-child startup; details below. Complete validated
folder/ZIP import publication remains a gate.

The [binding continuation audit](cubism-api-audit.md) found no released upgrade
that supplies the missing controls. The reviewed current main also removes
`LoadFromJsonString`, so the audited 1.0.0 wheel remains pinned. No official SDK
was downloaded and no SDK terms were accepted in this continuation.

## Historical real local prototype evidence

On this Windows host, with PySide6 6.12.0 and PyOpenGL 3.1.10:

| Model | Native frames | Parameters/drawables | Physics outputs | Result |
| --- | --- | --- | --- | --- |
| Witch (魔女) | 244 | 279 / 617 | 228 | Native textured avatar rendered; numeric lip/physics output changed |
| IceGirl | 245 | 246 / 363 | 188 | Native textured avatar rendered; expression catalogue has 20 entries; one was selected |

Both probes ran four seconds after native initialization, used a Qt framebuffer
with 8 alpha bits, and produced transparent, opaque, and partial-alpha pixels.
Witch's sampled output contained 2,666 zero-alpha, 1,305 opaque, and 163 partial
pixels; IceGirl contained 2,976 / 951 / 207. The framebuffers were visually inspected:
textures, silhouettes, face/eyes/hair and transparent surroundings appeared correct.
That observation does not prove all animation or clipping modes.

`SetWindowDisplayAffinity(WDA_EXCLUDEFROMCAPTURE)` succeeded and
`GetWindowDisplayAffinity` returned `0x11` for both top-level overlay windows.
This is native API evidence; no real screen-capture exclusion comparison has been
accepted. Both probes ran at device pixel ratio 1.0. Multiple monitors, DPI
transitions, GPU variation, suspend/resume, repeated model switching, and
clean-machine packaged rendering remain required physical checks.

Models were opened from explicitly selected read-only paths in the reference
repository. No model binary, texture, motion, or private screenshot is tracked.
Machine-specific reports and framebuffer images are under ignored
`.local/native-audit/`.

## Historical same-process switching evidence

`AvatarOverlay.switch_model()` now validates a candidate before replacing the
active model, keeps native operations on its owning GUI/OpenGL context, and
retires the old renderer after the replacement is ready. Recoverable validation,
load, and resize failures preserve the active model. Resource-retirement errors
and final shutdown errors remain explicit report failures. The direct-path
overlay API remains synchronous feasibility code. This section records the earlier
single-window implementation. Production `AvatarSession` now uses isolated child
windows and private snapshots, as described in the following section.

The initial cooperative-thread filesystem defect is now resolved for Python
avatar validation, preparation, and lease cleanup. `AvatarFileTask` runs each
stage in a killable owned process. Only a socket/token crosses spawn bootstrap;
bounded JSON requests and replies use timed incremental I/O. Success waits for
clean child exit and handle/socket release. The parent reserves an exclusive
directory before preparation, so cancellation or a child crash before its reply
retains an exact cleanup lease. Failed cleanup reports a visible error and can
retry once on the next explicit selection.

Windows cache ancestry and the owned directory are pinned during file operations
with list-directory access and read-only sharing, rejecting reparse points and
blocking rename/write/reparse races. Cleanup uses only the known file and owned
directory node, with no recursive deletion. Process and lease locks respect
remaining budgets; contended closes cannot spawn duplicate cleanup children.

Real spawned fixtures prove stalled validation timeout, cancellation/crash during
partial preparation, unread large requests, and partial replies. This addresses
controlled worker stalls while the parent survives. The later snapshot/renderer
changes address final asset reads and candidate failure containment. The later
parent-crash matrix below supersedes this checkpoint's missing orphan recovery;
complete import publication remains unaccepted.

Witch → IceGirl → Witch ran in one window and SDK lifetime on this host:

| Selection | Frames | Parameters / drawables | Alpha samples: zero / opaque / partial |
| --- | --- | --- | --- |
| Witch | 238 | 279 / 617 | 2665 / 1309 / 160 |
| IceGirl | 251 | 246 / 363 | 2977 / 961 / 196 |
| Witch | 251 | 279 / 617 | 2663 / 1302 / 169 |

Both switches succeeded, the IceGirl expression was selected, and final window
closure released SDK ownership without a reported error. Evidence is in ignored
`.local/native-audit/switch-probe.json`. After adopting the safer string loader,
a separate Witch probe rendered 116 frames and shut down cleanly; evidence is
`.local/native-audit/snapshot-load-probe.json`. These are native host observations,
not full animation, DPI, capture-exclusion, or clean-machine acceptance.

The final frozen launcher also rendered Witch for 108 frames with developer
directories removed from PATH. Initial frozen rendering failed because the
specification omitted the SDK's FrameworkShaders data; reproducing that omission
in source produced the same OpenGL error. The bundle now includes those resources
and checks their presence. Evidence is `.local/continuation-frozen-avatar.json`.
This verifies packaged startup on the development host, not a clean machine.

The asynchronous continuation repeated Witch -> IceGirl -> Witch:

| Selection | Frames | Prepared torso parameters | Alpha: zero / opaque / partial |
| --- | --- | --- | --- |
| Witch | 236 | 3 | 2636 / 1315 / 183 |
| IceGirl | 251 | 0 | 2977 / 961 / 196 |
| Witch | 251 | 3 | 2633 / 1309 / 192 |

Both switches and the IceGirl expression succeeded. Window/SDK release and owned
worker shutdown passed; the derived physics cache was empty afterward. Witch's
final framebuffer was visually inspected. Evidence:
`.local/native-audit/async-switch-probe.json` and its ignored screenshot. Headless
checks separately found 279 Witch and 246 IceGirl parameters; the malformed MOC
fixture was rejected while its parent survived. These are local native checks,
not full controller, arbitrary-asset, mixed-DPI, or capture acceptance.

The rebuilt frozen launcher rendered Witch for **100 frames**, with three
prepared torso parameters and confirmed worker shutdown, using an explicit
repository data directory and PATH restricted to Windows. Frozen doctor/setup
and silent WASAPI checks also passed. Evidence: `.local/async-frozen-avatar.json`,
`.local/async-frozen-doctor.json`, `.local/async-frozen-setup.json`, and
`.local/async-frozen-audio.json`. The frozen cache was empty after shutdown.

With filesystem processes enabled, Witch -> IceGirl -> Witch produced
**238 / 251 / 251 measured frames**, again with 3 / 0 / 3 prepared body parameters.
All selections had transparent, opaque, and partial alpha; expression/switching,
window/SDK release, and worker cleanup passed. The final Witch image was inspected
and the cache was empty. Evidence: `.local/native-audit/file-worker-switch.json`.
The rebuilt frozen launcher rendered **101 frames** and stopped its workers with
an empty cache. Frozen doctor/setup/silent audio also passed with developer paths
removed; `.local/file-worker-frozen-*.json` records these host checks.

## Private snapshots and isolated renderer children

Production setup, `--avatar`, and the switching probe use this pipeline:
validate source paths, inspect the original model in a headless child, copy all
referenced assets into an exclusive flat cache directory, inspect the staged
model again, and start an isolated Qt/SDK renderer. Parameter catalogues must
match. Parent Qt objects contain reports and bounded preview images, with no
native model or asset loading.

The staging worker verifies copied hashes and applies the torso physics transform.
It rewrites supported model references, including motion sound references, to
private relative names. Caps remain 4096 files, 128 MiB per file, 512 MiB total,
8192 pixels per dimension, and 128 Mi texture pixels in aggregate. Witch's two
textures require 96 Mi pixels; the initial 64 Mi aggregate cap rejected this
required fixture and was corrected without removing the bounds.

Trusted manifest text travels in memory. The renderer checks its disk copy and
asset hashes, then holds Windows read and ancestry pins through SDK disposal.
Source bytes are captured during staging, rather than at initial validation.
Cleanup removes only predetermined flat files and the owned directory; unknown
files survive and make cleanup fail visibly.

A candidate renders while transparent and mouse-disabled. An actual successful
frame precedes readiness; a matching activation acknowledgment requires another
successful frame before the parent retires the old child. Terminal failure/close
events win over queued acknowledgments. Superseded generations and unaccepted
expression acknowledgments cannot commit state. Shutdown retains reported errors
from earlier retired children and distinguishes graceful native close proof from
mere process termination.

The native check exposed a pinned SDK defect: sorting model JSON object fields
caused an access violation, while identical staged assets with source field order
loaded successfully. Vendor-consumed model/physics JSON now preserves order;
transport admission requires the exact rewritten text. Manifest serialization
remains deterministic. The isolated headless pipeline then passed with 279 Witch
parameters and 3 body axes. Evidence: `.local/native-audit/snapshot-headless-fixed.json`;
the isolated diagnostic variants are under `snapshot-headless-debug/`.

Historical source Witch -> IceGirl -> Witch produced **242 / 254 / 243 frames** with
3 / 0 / 3 prepared body axes. All selections retained `[750, 206, 420, 620]`
geometry, had transparent/opaque/partial alpha, and the IceGirl expression was
acknowledged. Both switches, SDK/window release, worker shutdown, and empty-cache
cleanup passed. The final Witch framebuffer was inspected. Evidence:
`.local/native-audit/isolated-switch.json` and its ignored screenshot. This is
isolated-process switching; historical same-process checks above remain separate.

Full PNG/JPEG codec admission now runs in the pinned renderer child before any
SDK loading. It checks format, dimensions, aggregate pixels, decoded size, and
successful complete decoding with a 256 MiB per-image allocation bound. A PNG with
valid header/CRCs but invalid compressed data was initially tolerated by the
binding; the child now rejects it as `invalid_texture`. The actual containment
probe retained the visible old Witch renderer, which advanced **32 -> 170 -> 233
frames**, while the failed candidate never activated. Parent timers continued,
both children/pins shut down cleanly, all workers stopped, the cache was empty,
the synthetic fixture was removed, and its source MOC hash was unchanged.
Evidence: `.local/native-audit/isolation-source.json`; probe exit code 0.

The rebuilt frozen prototype passed doctor, setup, Witch avatar, and silent WASAPI
checks with PATH restricted to Windows directories and Python environment variables
removed. Avatar rendering produced **113 frames**, with three body axes and explicit
window/SDK/pin shutdown proof, stopped workers, and an empty cache. Silent audio
played 4,800 frames including the 200 ms pause, with clock 9,600/32,000 and zero
padding. Physical AEC remains false. Evidence: `.local/isolated-frozen-*.json`,
`.local/build-isolated-avatar.log`, and the ignored framebuffer screenshot.
This is development-host packaging evidence, rather than clean-Windows acceptance.

## Abrupt parent exit and cache recovery

Every avatar and audio process launch first establishes a Windows Job Object
with kill-on-close protection. Its sole handle remains in the primary process
and is non-inheritable. Windows stops descendants when that process exits,
including termination and `os._exit`; no PID-only orphan termination is used.
Job assignment failure prevents worker launch.

Production staging durably writes a DPAPI CurrentUser ownership journal before
exclusive directory creation. Chained claims record the directory and every
empty output file's volume, file identity, and creation time before asset bytes
are written. Complete authenticated claims survive an interrupted final append.
The actual spawning process supplies the primary owner identity; request JSON
cannot select it. Renderer pins still remain in place through native disposal.

An owned bounded file worker recovers only the explicitly selected cache before
an avatar load. Recovery keeps live owners, unknown owner state, untrusted or
missing required journals, replacement identities, reparse nodes, hardlinks, and
unknown data. It admits the whole directory before removing files, holds deletion
handles against replacement, and removes the journal only after the directory
is gone. Cleanup errors stop loading with the existing visible retry path.
Required missing journals preserve existing snapshots; no recursive deletion is
performed. Interrupted staging can reclaim empty predetermined output files.

Source crash probes passed all six bootstrap/partial-copy/active-renderer cases
across forced termination and abrupt exit. The partial child had written one
claimed MiB; the renderer had activated and drawn real Witch frames. Windows
stopped each observed child, restart recovered the dead owner's snapshot, and
unrelated processes plus live/unsigned fixtures survived. These are termination
and recovery checks, not proof of graceful SDK disposal during a crash.

Eight historical alternating Witch/IceGirl replacements passed with 94 / 94 / 91 / 96 /
94 / 94 / 91 / 94 / 94 measured frames, all alpha classes, expression
acknowledgment, clean SDK/window/worker shutdown, and an empty snapshot cache.
Each selection creates a fresh renderer process and GL context. This replacement
checkpoint did not force context destruction. The controlled teardown and power
transition checks below extend it; actual driver reset, physical system sleep,
mixed DPI, real capture exclusion, missing animation APIs, physical AEC, broader
lifecycle integration, and clean-machine acceptance remain open.

Use fresh isolated directories for the explicit crash harness:

```powershell
& .venv/Scripts/python.exe scripts/probe_parent_crash.py --stage bootstrap --method terminate --data-dir .local/native-audit/crash-bootstrap-new
& .venv/Scripts/python.exe scripts/probe_parent_crash.py --stage partial --method os-exit --data-dir .local/native-audit/crash-partial-new
& .venv/Scripts/python.exe scripts/probe_parent_crash.py --stage renderer --method terminate --model '<selected model3.json>' --data-dir .local/native-audit/crash-renderer-new
& .venv/Scripts/python.exe -m amika --recover-avatar-cache --data-dir .local/native-audit/crash-renderer-new --report .local/native-audit/recovery-new.json
```

The hidden fixture entrypoint accepts only repository paths. The harness can
select the directory prototype with `--executable dist/Amika/Amika.exe`; installed
layouts are rejected. Latest source/frozen results are in `STATUS.md`.

## Context teardown and power transitions

The renderer watches its `QOpenGLContext.aboutToBeDestroyed` signal and checks
context validity before native evaluation or drawing. Normal Qt teardown releases
the model and SDK while the context is still current, then reports `context_lost`.
An already-invalid context skips unsafe native GL disposal, retains ownership and
snapshot pins until the isolated child exits, and reports failed cleanup evidence.
Process termination alone does not establish graceful native disposal.

The session permits one automatic context recovery per explicitly selected model.
It retains the source selection and logical geometry, retires the failed child,
and waits for it to stop with window/SDK/pin close proof and no cleanup error.
It then runs the existing validation, headless preflight, private staging, and
candidate activation pipeline again. The replacement needs a fresh-frame
activation acknowledgment before publishing readiness. Missing close proof,
cleanup errors, or the retirement deadline stop recovery visibly. Further context
failure requires an explicit retry. New selection, suspend, and close fence old
preparation, readiness, activation, and recovery callbacks by generation.

The Windows power observer copies the Qt-owned power message and queues
deduplicated suspend/resume transitions onto the GUI thread. It neither handles
Windows power requests nor runs consumers inside the native filter. Suspend
cancels preparation and requests child close without joining on an interactive
slot. Resume waits for retained native close proof, revalidates the latest
explicit selection, and rebuilds the avatar at its saved geometry. Already-closed
owners retain their cleanup evidence; duplicate resume notifications do not
create extra children.

`--avatar-lifecycle-probe` tears down one real Qt context by reparenting its owned
widget and injects scoped Windows power notifications. Historical source Witch and IceGirl
each passed two cycles of context recovery plus suspend/resume reconstruction.
Both retained `[750, 206, 420, 620]` geometry, confirmed graceful old-child
window/SDK/pin release, and stopped owned workers with no recorded cleanup error.
Each report records two automatic recovery successes and two resume rebuilds.
Evidence: `.local/native-audit/lifecycle-source.json` and `lifecycle-icegirl.json`.
These are real Qt context teardowns and injected power transitions; the reports
retain `driver_reset_verified: false` and
`physical_suspend_resume_verified: false`.

Three source application start/render/shutdown runs also passed with **39 / 41 /
40 frames** and stopped workers. Evidence: `.local/native-audit/restart-source-1.json`
through `restart-source-3.json`. The owning deterministic suite checkpoint passed
**737 tests**, with two host symlink-permission skips, in 67.52 seconds. Latest
source/frozen counts and packaging results are recorded separately in `STATUS.md`.

The historical rebuilt frozen Witch and IceGirl probes also passed two cycles each with
PATH restricted to Windows directories and `PYTHONHOME`/`PYTHONPATH` removed.
Context recovery, injected power reconstruction, stopped workers, saved geometry,
and old window/SDK/pin release all passed; Witch/IceGirl retained 3/0 prepared body
axes. Reports: `.local/native-audit/lifecycle-frozen-witch.json` and
`lifecycle-frozen-icegirl.json`. Driver-reset and physical-sleep verification
remain false in both. Prototype build and bundle audit passed, with evidence in
`.local/build-native-lifecycle.log` and `.local/final-audit/bundle.json`. These are
development-host frozen checks; clean-Windows acceptance remains required.

Final frozen startup/render/shutdown runs produced **38 / 39 / 39 frames** with
clean window/SDK/pin release and stopped workers. Frozen setup also opened and
closed cleanly. Silent WASAPI played 4,800 frames including the final 200 ms
pause, with clock position/frequency 9,600/32,000, zero padding, confirmed drain,
and a stopped worker. Physical AEC remains false. All used Windows-only PATH and
removed Python environment variables. Evidence: `.local/native-audit/restart-frozen-1.json`
through `restart-frozen-3.json`, `lifecycle-frozen-setup.json`, and
`lifecycle-frozen-audio.json`. Final Ruff passed.

Use an explicitly selected local model and isolated repository data:

```powershell
& .venv/Scripts/python.exe -m amika --avatar-lifecycle-probe --avatar '<selected model3.json>' --data-dir .local/native-audit/lifecycle-new --report .local/native-audit/lifecycle-new.json
& .venv/Scripts/python.exe -m pytest tests/test_avatar_context.py tests/test_avatar_session_recovery.py tests/test_desktop_power.py -q --basetemp .local/pytest-lifecycle-new
```

The lifecycle probe does not reset the desktop GPU, put Windows to sleep, or
record microphone audio. Full visual/controller parity, behavior after driver loss,
physical suspend/resume, target-device/DPI checks, and release acceptance remain
required.

## Run the probe

The separate `--avatar-display-probe` now exercises the actual isolated avatar's
unscaled framebuffer and GDI exclusion over an application-owned backplate. It
samples only a central native-client crop, returns bounded pixel counts, restores
production affinity and geometry, and saves no captured desktop pixels.
Historical native Witch and IceGirl source checks passed at DPR 1.0 on the single-monitor
host. This proves the measured GDI path; other capture backends and mixed-DPI
behavior remain unaccepted. `native-display.md` records commands and current
source/frozen evidence. Its optional observer listens for native hardware events
without resetting the GPU, suspending Windows, or changing display settings.

`--cubism-audit` performs public surface and bounded native-artifact inspection
without creating a model. The recognized pinned identity does not imply the
missing renderer contract has passed; same-model frame semantics, full visual
parity and distribution approval remain explicit blockers in `cubism-api-audit.md`.

From the project environment:

```powershell
$env:PYTHONPATH = Join-Path (Get-Location) 'src'
& .venv/Scripts/python.exe scripts/probe_live2d.py --model '<selected Witch.model3.json>' --data-dir .local/native-audit/data --seconds 4 --report .local/native-audit/probe.json --screenshot .local/native-audit/probe.png
& .venv/Scripts/python.exe scripts/probe_live2d.py --model '<selected Witch.model3.json>' --switch-model '<selected Witch.model3.json>' --data-dir .local/native-audit/data --seconds 4 --report .local/native-audit/reload-probe.json
& .venv/Scripts/python.exe -m pytest tests/test_avatar_model.py tests/test_avatar_binding.py tests/test_avatar_overlay.py tests/test_avatar_physics.py tests/test_avatar_file_worker.py tests/test_avatar_preflight.py tests/test_avatar_loading.py tests/test_avatar_loader.py tests/test_avatar_session.py tests/test_avatar_probe.py -q --basetemp .local/pytest-avatar
```

The probe's sinusoidal lip/head input is a feasibility stimulus, not a replacement
for Amika's authored controllers. The earlier filesystem-worker avatar checkpoint
passed **160 tests** with **one optional symlink test skipped** because the host lacks symlink creation
permission. They cover safe snapshot loading, isolated preflight, physics preparation,
generation fencing, switching/rollback/cleanup,
reference-path escapes, Windows drive/UNC/stream paths,
read-only validation, pose evaluation order, parameter limits, missing-parameter
fallback, invalid values, and bounded suspend deltas. Native screenshot and API
results are recorded separately from those deterministic tests. Current totals
and isolated-renderer commands/results are recorded in `STATUS.md`.
