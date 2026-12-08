# Native audio feasibility

The Windows audio gate is **not passed**. This prototype negotiates a genuine
Windows Voice Capture DMO and plays PCM through Qt. Physical speaker echo
rejection, intelligible spoken interruption, device changes, and packaged
capture remain acceptance work. Neither device enumeration nor a silent
playback test demonstrates echo cancellation.

## Implemented prototype

- `src/amika/audio/dmo.py` uses `ctypes` COM calls to `CWMAudioAEC`,
  `IMediaObject`, and `IPropertyStore`. It configures and reads back
  SINGLE_CHANNEL_AEC, source mode, default render/capture endpoints, manual
  features, noise suppression, automatic gain, and echo suppression. It
  negotiates mono PCM16 at 16 kHz. COM objects stay on their owning thread.
- Merely probing does not call `AllocateStreamingResources`, open a microphone,
  or start playback. The explicit capture method allocates resources, pulls
  bounded PCM output via `IMediaBuffer`, checks cancellation, and frees them.
- `src/amika/audio/qt_playback.py` plays PCM16 through `QAudioSink` on the GUI
  thread. Leading/trailing silence is actual PCM in the same buffer. Qt's
  `processedUSecs()` and Idle state report ring-buffer consumption; they do not
  expose the WASAPI host padding or hardware clock. The prototype reports this
  consumption separately and refuses a successful speech acknowledgment until
  a vetted native rendered-frame/drain callback is supplied. The new WASAPI
  player below owns a separate stream and never uses its clock to validate
  the unrelated Qt stream.
- `wasapi.py`, `wasapi_worker.py`, and `wasapi_player.py` add a Python ctypes
  WASAPI PCM prototype. One owned process creates `IAudioClient`,
  `IAudioRenderClient`, and `IAudioClock` for the same default output stream.
  The complete segment, including pause PCM, is queued before starting. A
  successful result needs a monotonic native clock covering every frame,
  zero endpoint padding, successful native cleanup, and owned-process exit.
  Wall time can fail a stalled stream but cannot acknowledge playback.
  Qt polls immutable progress/results; process startup, IPC, and reaping stay
  on a controller thread. Cancellation and mute invalidate ownership before
  retiring the worker. The bounded `close()` join is used after the GUI loop exits.
- Playback identities include turn, speech, segment, mute revision, and
  generation. Cancellation and mute fence stale callbacks, and use Qt reset
  to discard queued audio. A failed output device or unverified drain cannot
  generate a successful playback acknowledgment. An early partial drain
  cannot acknowledge a later final pause.
- `capture_probe.py` separates device-free input preparation from explicit
  recording. It requires a selected WAV and isolated output storage, admits
  bounded PCM, and retains unresolved worker/output cleanup for explicit retry.
  `CaptureWorker.poll()` reads immutable state only; a controller thread owns
  spawning, framed bounded JSON/base64 socket IPC, deadlines, and process reaping.
  Success requires complete PCM, natural child exit, and closed sockets/process
  handles. Another recording is blocked while previous cleanup remains unresolved.
- Native PyAV decoding, staged STT/TTS, speech queues, PTT and VAD are now wired;
  see [native voice](native-voice.md), [input](native-input.md) and
  [hearing](native-hearing.md) for deterministic checks and remaining device gates.
  The standalone WASAPI prototype prebuffers one
  segment of at most 30 seconds including pauses. It does not support streaming
  refill or cross-segment gapless playback yet. This prototype accepts PCM16 WAV
  fixtures; physical and clean-machine speech acceptance remain separate work.

## Reproduction

From `amika-python` in PowerShell:

```powershell
.venv/Scripts/python.exe scripts/probe_audio.py --json
.venv/Scripts/python.exe scripts/probe_audio.py --silent-playback --json
.venv/Scripts/python.exe -m amika --audio-playback-probe --report .local/wasapi-source.json
.venv/Scripts/python.exe -m pytest -q tests/test_audio_clock.py tests/test_audio_dmo.py tests/test_audio_qt_playback.py tests/test_audio_capture_worker.py
```

The second command explicitly starts a silent 100 ms PCM output followed by a
200 ms PCM pause. It never captures microphone audio. Both probes succeeded
locally on 2026-11-13 with Python 3.11 x64 and PySide6 6.12.0: one input and two
output devices were enumerated, default output supported mono PCM16 at 16 kHz,
DMO property readback and media type negotiation succeeded, and Qt consumed
the complete silent buffer including pause data. The corrected report is
`qt_buffer_consumed: true`, `played: false`, and
`reason: device_drain_unverified`. All 19 audio regressions passed, including
partial drain, mute/stale ownership, reentrant takeover, invalid hardware clock,
COM ABI/buffer bounds, and owned capture-process timeout cleanup.

The new `--audio-playback-probe` command plays only 100 ms of silence and a
200 ms PCM pause. `scripts/probe_audio.py --wasapi-silent-playback --json` runs
the same implementation. It never opens a microphone or reads application
settings. The report separates native clock/padding evidence, worker cleanup,
and `physical_aec_passed: false`. Exact continuation test and frozen-bundle
results are recorded in `STATUS.md`; passing a silent stream does not establish
speaker audibility, echo rejection, or device-switch acceptance.

The initial prototype reported `played: true` from Qt ring-buffer consumption.
An audit of exact Qt 6.12 source showed that this overstated hardware drain.
The implementation and evidence above are corrected; the initial result is
not physical playback or final-pause acceptance evidence.

PySide6 6.12 exposes current `QtAudio.State/Error` values from `QAudioSink`;
deprecated `QAudio` enum aliases compare unequal. The implementation uses
`QtAudio` and polls the sink. A first prototype using the deprecated alias
misclassified NoError as a device failure; the actual sink and corrected
playback probe succeeded. This is an implementation fix, not hardware evidence.

## Preparation without devices

Preparation validates the explicitly selected fixture, duration, and new output
path. It does not open a microphone, start playback, create the recording
directory, or write a recording WAV. The module/frozen commands can save an
explicitly requested JSON report. These examples require an already selected
local fixture; the document does not select speech on the user's behalf:

```powershell
.venv/Scripts/python.exe scripts/probe_audio.py --prepare-capture --capture-seconds 10 --playback .local/audio-probe/far-end.wav --output .local/audio-probe/source-data/aec-test.wav --data-dir .local/audio-probe/source-data
.venv/Scripts/python.exe -m amika --prepare-audio-capture --capture-seconds 10 --playback .local/audio-probe/far-end.wav --output .local/audio-probe/source-data/aec-test.wav --data-dir .local/audio-probe/source-data --report .local/audio-probe/source-plan.json
dist/Amika/Amika.exe --prepare-audio-capture --capture-seconds 10 --playback .local/audio-probe/far-end.wav --output .local/audio-probe/frozen-data/aec-test.wav --data-dir .local/audio-probe/frozen-data --report .local/audio-probe/frozen-plan.json
```

On 2026-11-13, source and frozen preparation passed with a synthetic PCM fixture
that was never played: `.local/audio-capture-plan/source-plan.json` and
`.local/audio-capture-plan/frozen-plan.json`. Both report `prepared: true` while
`capture_started`, `playback_started`, `output_saved`, `gate_passed`, and
`physical_aec_passed` remain false. The frozen run exited 0 with a Windows-only
PATH and no PYTHONHOME/PYTHONPATH; its planned data directory was not created.
`speech_content_reviewed: false` explicitly distinguishes valid PCM from a
reviewed spoken fixture. This evidence establishes preparation only.

The selected fixture must contain nonzero uncompressed PCM16 frames, one or two
channels, 8–192 kHz, at most 120 seconds and 16 MiB of PCM. Truncated/excessive
declared data is rejected. The destination must be a new `.wav` beneath an
explicit repository `.local` data directory; traversal, reparse aliases, and
overwrite are rejected. Missing `--playback` is rejected; there is no tone fallback.

## Explicit physical probe

Only run this with the user present and after choosing the far-end fixture.
It opens the default microphone, plays a selected WAV repeatedly through the
default speaker, and saves the processed microphone audio locally:

```powershell
.venv/Scripts/python.exe scripts/probe_audio.py --capture-seconds 10 --playback .local/audio-probe/far-end.wav --output .local/audio-probe/source-data/aec-speaker-test.wav --data-dir .local/audio-probe/source-data
dist/Amika/Amika.exe --audio-capture-probe --capture-seconds 10 --playback .local/audio-probe/far-end.wav --output .local/audio-probe/frozen-data/aec-speaker-test.wav --data-dir .local/audio-probe/frozen-data --report .local/audio-probe/frozen-capture.json
```

Use a fresh WAV destination in isolated `.local` storage for each take. Confirm
that the operator can hear the fixture in the speakers and that the default
Windows microphone is unmuted. Record a quiet take and a speaking take at the
same speaker volume. The speaking take checks whether the microphone path can
pick up near-end speech. When both take levels stay at the noise floor, the
quiet take alone provides no evidence of echo rejection. Keep recordings
local and check intelligibility separately from voice-detector events.

The DMO requires an active stream on the selected render endpoint. Qt and the
probe select defaults. Before supporting other devices, map Qt endpoint IDs
to verified IMMDeviceCollection indices and retire old capture/playback
sessions on changes. Capture is bounded to 30 seconds of PCM in an owned spawn
process. The GUI polls without blocking; a stalled native call causes that
owned worker to be terminated at its deadline. Ctrl+C cancels the manual probe.
The report preserves unsuccessful cleanup, and `retry_capture_cleanup()` retries
retained handles without opening devices. Failed or cancelled capture does not
publish a recording. Complete WAV bytes are constructed in memory and written
through an exclusive `CREATE_NEW` final handle; readers cannot access partial
bytes. A partial write is deleted through its owned handle, which remains retained
if cleanup fails. This publication uses no temporary-file rename.

The capture harness and worker have 58 passing device-free audio regressions,
covering admission, synthetic PCM publication, startup/cancellation failures,
partial/oversized IPC, deadlines, natural exit, handle release, and cleanup retry.
The combined audio/power run passed 98 tests. These fixtures do not demonstrate
acoustic AEC; current full-suite and bundle results are recorded in `STATUS.md`.

For acceptance, verify far-end spoken audio without near-end speech does not
trigger the reference RMS VAD, then verify intelligible near-end speech and
proactive-only barge-in while far-end speech plays. Repeat with mute, rapid
PTT/cancel/restart, microphone/output unplug and switch, suspend/resume, and the
frozen app. Preserve reference VAD thresholds: start 0.055, stop 0.035, silence
900 ms, minimum segment 400 ms; proactive barge-in sustains 200 ms at 1.5 times
the start threshold with at most 100 ms sample gaps. These thresholds and the
native VAD policy now has deterministic regression coverage. The physical test
sequence remains an unaccepted device gate.

## Provenance

Windows SDK `wmcodecdsp.h` defines the DMO class and property keys. The inspected
header is SDK 10.0.16299.0 in the read-only upstream mirror:

- [SDK header](https://github.com/tpn/winsdk-10/blob/master/Include/10.0.16299.0/um/wmcodecdsp.h)
- [Microsoft Voice Capture DSP](https://learn.microsoft.com/en-us/windows/win32/medfound/voicecapturedmo)
- [Microsoft device indices contract](https://learn.microsoft.com/en-us/windows/win32/medfound/mfpkey-wmaaecma-device-indexesproperty)
- [Qt QAudioSink](https://doc.qt.io/qt-6/qaudiosink.html)
- [WASAPI stream clock position](https://learn.microsoft.com/en-us/windows/win32/api/audioclient/nf-audioclient-iaudioclock-getposition)
- [WASAPI clock frequency](https://learn.microsoft.com/en-us/windows/win32/api/audioclient/nf-audioclient-iaudioclock-getfrequency)
- [WASAPI endpoint padding](https://learn.microsoft.com/en-us/windows/win32/api/audioclient/nf-audioclient-iaudioclient-getcurrentpadding)
- [Qt 6.12 WASAPI buffer submission](https://github.com/qt/qtmultimedia/blob/v6.12.0/src/multimedia/windows/qwindowsaudiosink.cpp)
- [Qt 6.12 ring-buffer processed frame accounting](https://github.com/qt/qtmultimedia/blob/v6.12.0/src/multimedia/audio/qaudiosystem_platform_stream_support.cpp)

The upper 16 device-index bits select rendering and lower 16 bits capture;
each -1 selects its default. Property PIDs include FEATURE_MODE at 5, so noise
suppression is 8, AGC is 9, and echo suppression is 10. The adapter does not
redistribute a Windows SDK header or DLL; Windows supplies the DMO.

## Packaging limits

The non-capturing audio doctor needs Python ctypes, PySide6.QtMultimedia,
Qt6Multimedia and its runtime dependencies. PyInstaller's Qt hooks must collect
the relevant plugin/DLL dependencies, and the frozen doctor must run after the
source environment has been removed from PATH. Successful enumeration in the
frozen app does not prove frozen speaker playback or DMO capture.

The standalone player diagnostic accepts PCM16 WAV. Native chat now decodes
compressed speech through PyAV; installed codec versions and notices are
recorded in [native voice](native-voice.md), with redistribution acceptance still
pending. Qt/QtMultimedia and any collected FFmpeg DLLs
retain their applicable licenses; the release notices must reflect the actual
bundle. ctypes uses the Windows-supplied DMO; comtypes is not required by this
implementation. Native playback and explicit capture use multiprocessing spawn.
The source and frozen entrypoints now call `multiprocessing.freeze_support()`
before launching their application flow; the frozen entrypoint dispatches child
workers before importing the GUI entry module. Packaged silent playback is
available through `Amika.exe --audio-playback-probe`. The directory prototype
`dist/Amika/Amika.exe` also exposes preparation and explicit microphone capture
through `--prepare-audio-capture` and `--audio-capture-probe`. Frozen preparation
and the frozen doctor passed; packaged microphone capture and full speech
playback still require separate physical acceptance and clean-machine testing.
