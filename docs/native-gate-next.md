# Remaining native gate work

Current character scope and further native acceptance cover Witch only. The
dual-model observations below are historical evidence from before other
character models were retired; they do not require continued support or assets.

Read-only gate review: 2026-11-13 (Asia/Jakarta). No microphone capture,
spoken playback, real provider request, dependency installation, SDK download,
license acceptance, or reference application execution occurred in this review.
Context-loss and Windows power recovery have separate owning changes; their
current results belong in [STATUS.md](../STATUS.md).

Historical follow-up on 2026-11-14: the user accepted official SDK acquisition agreements.
Native SDK 5-r.5 now has a header-reviewed Python Core bridge and successful
isolated Witch/IceGirl parameter/part/evaluated-geometry and independent synthetic
track checks on Core 6.0.1. The Python Qt/OpenGL path now has actual source/frozen
Witch/IceGirl rendering evidence, and an explicit animation-component diagnostic
composes selected motion/expression/physics assets. This closes scoped access and
rendering feasibility through the new path. The installed-wheel review below
remains historical evidence. Production renderer integration, authored
controllers/full visual comparison, physical audio and mixed-DPI gates remain
open. Exact contracts, commands and separate evidence are in
[native-core-sdk.md](native-core-sdk.md), [native-opengl.md](native-opengl.md) and
[native-animation.md](native-animation.md).

## Installed Cubism API

Fresh inspection of this repository's Python 3.11 environment confirms only
`live2d-py==1.0.0`, reporting Cubism Native SDK `5-r.5`. The actual native
`Model` method list, rather than only its incomplete type stub, provides
parameter access, fine-grained component updates, string loading, and drawable
IDs/vertices/indices. It provides no independent motion-manager handles,
evaluated drawable opacity/dynamic visibility getters, part-opacity getter,
standalone Core evaluation, or explicit renderer-target API.

PE inspection of `.venv/Lib/site-packages/live2d/_live2d.pyd` confirms the sole
export is `PyInit__live2d`; its imports contain no separate Cubism Core DLL.
There is no exposed Core-model capsule/accessor. The installed pure Python
`live2d.v2` framework identifies itself as Cubism 2 and cannot supply the selected
Cubism 3+ MOC3 models' missing controls. No locally installed public API closes
these gaps.

Retain the pinned binding while evaluating a documented public replacement or
upstream extension against [the acceptance contract](cubism-api-audit.md).
Current upstream research already found no added required hooks and removal of
`LoadFromJsonString`. An official Core route needs deliberate SDK/license review
and Python motion/physics/rendering integration. Private object offsets,
undocumented structure assumptions, and an extra model evaluated offscreen do
not satisfy the same-model frame contract. SDK-owned draw sorting does not by
itself require an application-facing render-order getter.

Reproduce public-surface inspection without opening a model or device:

```powershell
.venv/Scripts/python.exe -c "import live2d; print(live2d.__version__, live2d.__csm_version__); print(sorted(n for n in dir(live2d.Model) if not n.startswith('_')))"
```

## Audio preparation delivered

The capture harness now has separate preparation and recording entrypoints in
the source module and frozen directory prototype. Preparation requires an
explicit WAV, new output path, and repository `.local` storage. It opens no
devices, plays no audio, creates no recording directory, and writes no recording
WAV. An explicitly requested JSON report is separate from the planned recording.

```powershell
.venv/Scripts/python.exe scripts/probe_audio.py --prepare-capture --capture-seconds 10 --playback .local/audio-probe/far-end.wav --output .local/audio-probe/source-data/aec-far-only-01.wav --data-dir .local/audio-probe/source-data
.venv/Scripts/python.exe -m amika --prepare-audio-capture --capture-seconds 10 --playback .local/audio-probe/far-end.wav --output .local/audio-probe/source-data/aec-far-only-01.wav --data-dir .local/audio-probe/source-data --report .local/audio-probe/source-plan.json
dist/Amika/Amika.exe --prepare-audio-capture --capture-seconds 10 --playback .local/audio-probe/far-end.wav --output .local/audio-probe/frozen-data/aec-far-only-01.wav --data-dir .local/audio-probe/frozen-data --report .local/audio-probe/frozen-plan.json
```

The user selected preparation only. Source and frozen checks passed on
2026-11-13 using a synthetic, nonplayed fixture:
`.local/audio-capture-plan/source-plan.json` and
`.local/audio-capture-plan/frozen-plan.json`. Both retain false capture,
playback, recording-output, native-gate, and physical-AEC flags. Frozen preparation
exited 0 with a Windows-only PATH and PYTHONHOME/PYTHONPATH removed, without
creating its planned data directory. The frozen doctor also passed in
`.local/native-audit/lifecycle-frozen-doctor.json`. Valid PCM does not establish
spoken content: `speech_content_reviewed` remains false. No physical recording
or spoken playback occurred in these checks.

## Physical audio prerequisites

The explicit source/frozen probe can collect processed microphone PCM only. Its
capture mode uses `PcmPlayer`/Qt plus the Windows Voice Capture DMO; the separate
WASAPI silent probe's clock does not establish this Qt stream's drain.

- The user is present and explicitly selects a spoken far-end WAV. Use a local
  fixture under `.local/audio-probe/`; no fixture is selected by this document.
  The loader accepts uncompressed PCM16, one or two channels, 8,000 through
  192,000 Hz, at most 120 seconds, at most 16 MiB of PCM, and nonzero frames.
  Truncated or excessive declared data is rejected. Mono 16 kHz is a convenient
  fixture if the selected output supports it. No compressed decoder/resampler
  is supplied by this probe.
- Use real audible speakers and a microphone that receives their acoustic
  output. Headphone isolation alone cannot establish speaker echo rejection.
  Record Windows/default endpoint identities, driver versions, OS/app volume,
  microphone gain, room/placement, and fixture identity/hash with the result.
  Qt sets the sink volume to `0.5`; OS/device levels still affect the test.
- Enable Windows desktop microphone permission. Select matching stable default
  render/capture endpoints before starting: Qt opens its default output and the
  DMO sets `device_indexes=-1` for both defaults. Source-mode DMO needs an active
  stream on that render endpoint. Nondefault Qt-to-IMMDevice index mapping and
  switching are not implemented.
- Capture lasts 1 through 30 seconds in an owned spawn worker, with a controller
  deadline of capture duration plus 5 seconds. Playback repeats/trims the fixture
  to capture duration plus 5 seconds. Successful output is mono PCM16 at 16 kHz.
  Choose a new `.wav` destination beneath an explicitly selected data directory
  under this repository's ignored `.local`. Overwrite, traversal, and reparse
  aliases are rejected. The repeated Qt buffer is bounded to 32 MiB.

Only after those prerequisites and explicit authorization, the source command
for a ten-second collection is:

```powershell
.venv/Scripts/python.exe scripts/probe_audio.py --capture-seconds 10 --playback .local/audio-probe/far-end.wav --output .local/audio-probe/source-data/aec-far-only-01.wav --data-dir .local/audio-probe/source-data
dist/Amika/Amika.exe --audio-capture-probe --capture-seconds 10 --playback .local/audio-probe/far-end.wav --output .local/audio-probe/frozen-data/aec-far-only-01.wav --data-dir .local/audio-probe/frozen-data --report .local/audio-probe/frozen-capture.json
```

The output records `physical_aec_passed: false`; a nonempty recording and exit 0
establish collection only. Missing `--playback` is rejected; there is no tone
fallback. The packaged capture command exists, but frozen preparation/doctor
success does not establish packaged physical capture acceptance.

## Acceptance sequence and prerequisites still to implement

1. Collect far-end speech with the user silent, then far-end speech with a
   separately known near-end sentence spoken at a natural level. Keep distinct
   new output files and listen locally for residual far-end speech, near-end
   intelligibility, clipping, and dropouts. A gain-reduced/empty microphone
   signal is not acceptable echo rejection.
2. Once native VAD/proactive control exists, apply the reference start threshold
   `0.055`, stop threshold `0.035`, 900 ms silence, and 400 ms minimum segment.
   Proactive barge-in needs RMS strictly above `0.0825` for 200 ms with sample
   gaps no greater than 100 ms. Far-end-only speech must not trigger it; near-end
   speech during proactive playback must interrupt, retire old playback, and
   start capture. Ordinary processing/playback must retain its turn-taking gate.
   The reference RMS uses 512 byte-domain analyser samples on an animation-frame
   cadence; the PCM16/16 kHz port must verify an equivalent temporal window and
   normalization rather than asserting parity from unrelated RMS chunks.
3. Repeat with microphone mute, rapid PTT/cancel/restart, unplug/replug and
   default endpoint changes, suspend/resume, and the frozen application. Verify
   visible failure/retry and session retirement, no stale acknowledged playback
   or capture, and owned-process exit/handle release. The source collection
   script has no mute/PTT/proactive/device-switch controls, so it cannot execute
   or pass these lifecycle rows by itself.
4. Use the explicit frozen capture entrypoint to repeat the physical matrix
   with development Python removed from PATH. Record packaged-host
   evidence separately; later clean-machine release acceptance remains required.

## Regression evidence and remaining gaps

The capture harness/worker passed 58 device-free audio regressions, covering WAV
and path admission, synthetic PCM publication, startup failures, cancellation,
partial/oversized IPC, deadlines, natural child exit, handle release, and explicit
cleanup retry. `CaptureWorker.poll()` now reads immutable state; a controller
thread owns bounded framed JSON/base64 socket I/O and reaping. Success is withheld
until complete PCM and native process/socket cleanup are confirmed. Unresolved
cleanup blocks replacement capture. Complete WAV bytes use an exclusive
`CREATE_NEW` final handle; readers cannot access partial output, and failed write
cleanup retains the owned handle for retry. No temporary-file rename is used.

The combined audio/power run passed 98 tests. The full suite passed 737 tests
with 2 skipped, and the bundle audit passed. These are deterministic
regression and packaging evidence; they do not exercise acoustic AEC.

Remaining owning regressions accompany native VAD/proactive ownership, mute
revisions, device-session replacement, and recovery when those features are
ported. Numerical RMS fixtures must verify equivalent temporal windows and
normalization, and remain distinct from real far-end/near-end speech,
intelligibility, interruption, mute, switching, and frozen physical acceptance.

