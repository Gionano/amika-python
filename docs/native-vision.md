# Native vision monitor and capture

Open **Vision monitor** from chat. Opening it starts no screen capture, camera
discovery or provider request. Select a screen region in physical desktop pixels
and enable **Continuous**, or explicitly choose a camera and enable it. Both
sources default off in a new session. Images use the saved `vision` provider slot;
there is no fallback provider or automatic existing-state import.

Each monitor observes one shared session across chats. Screen and webcam have
independent session/generation identities and native capture owners. Closing one
monitor preserves another monitor's capture; closing the last monitor cancels
continuous capture/provider work and immediately clears visual context. Reopening
waits for old native/provider owners to settle before starting fresh sessions.

## Capture and admission

`vision/capture_worker.py` captures a selected screen region using the existing
Windows GDI backend on an owned thread. Same-thread GDI cleanup is retained and
retried on that owner. Webcam uses Qt `QCamera`, `QMediaCaptureSession` and
`QVideoSink`, selecting the exact device ID and an admitted camera format on an
owned background thread and Qt event loop. It retains only the newest native
video frame; conversion and encoding occur on its owner. Camera discovery is an
explicit bounded `CameraInventoryWorker` operation off the GUI thread.

Native images are limited to 4,096 pixels per dimension and four million pixels.
Inference/preview JPEGs fit within 1,280 by 720 while preserving aspect ratio;
small images are not enlarged. JPEG header/dimension admission precedes decoding.
Frames contain immutable JPEG bytes and source-sized luma signatures. Image bytes,
signatures, descriptions and retained credential/response owners are excluded from
public status events. No image recording file is created.

Capture samples at most once per second and delivers only its newest frame.
Signature grids are 128 by 72 for screen and 64 by 48 for webcam. Native smooth
resizing and the reference 77/150/29 luma rounding supply the signature. Screen
change uses the largest 8-by-6 tile difference with threshold 3; webcam uses mean
difference with threshold 5, bounded exposure compensation and a noise floor.
Native resizing is not a claim of identical browser interpolation or device quality.

## Description scheduling and freshness

`ContinuousVisionSource` admits exact source/session/generation identity,
increasing sequence, non-reversed capture timestamps and at most five seconds of
capture age. Future timestamps are rejected. One inference and one newest pending
frame are allowed per source, with at least two seconds between inference starts.
Unchanged captures reverify a matching observation without another provider call.

Current context requires fresh matching visual evidence. A changed scene can retain
an explicitly labelled recent observation while its new inference is pending;
expired/retired observations supply no context. Completion rejects retired sources
and frames older than five seconds, even when newer signatures are unchanged.
Status retirement clears images, pending work and observations while preserving
the actual inflight provider owner until cleanup completes.

The lazy description service streams only through the saved image-capable vision
slot, with a 30-second deadline, 8 KiB description and 4,096 stream-event bounds.
It keeps an independent iterator/registry cleanup ledger. Cancelled futures do not
establish cleanup. Failed native/provider cleanup retains owners and halts new
work. Qt polls immutable results and performs no native joins in GUI slots; final
joins occur during application shutdown.

## Fresh inspections

**Inspect now** requests a new capture with an optional bounded visual question.
It retires that source's prior work and waits for native/provider cleanup. The
temporary capture stops after its first admitted frame; description starts only
after successful intentional capture cancellation/clean completion and native
closure. Device/clock/image failure invalidates the held image. Cached continuous
observations never replace failed fresh capture.

The service API also supports separately selected temporary inspections without
an open monitor. These supply a request-bound result and do not activate continuous
visual context. Closing an inspection's originating monitor cancels it. Completed
inspection text clears on source retirement/reselection or a new continuous epoch.
Region or camera selection edits also cancel a temporary inspection while
continuous capture is off; an old selected-source frame cannot become its result.

## Verification and remaining work

Use fresh repository-local paths and one BLAS/OpenMP thread on this memory-limited
machine:

```powershell
$env:OPENBLAS_NUM_THREADS = '1'
$env:OMP_NUM_THREADS = '1'
.\.venv\Scripts\python.exe -m pytest tests/test_vision_signature.py tests/test_continuous_vision_source.py tests/test_vision_capture_worker.py tests/test_vision_capture_service.py tests/test_vision_session.py tests/test_vision_monitor_gui.py -q --basetemp=.local/pytest-vision-new
.\.venv\Scripts\python.exe -m amika --vision-probe --data-dir .local/vision-source-new --report .local/vision-source-new/report.json
.\dist\Amika\Amika.exe --vision-probe --data-dir .local/vision-frozen-new --report .local/vision-frozen-new/report.json
```

The probe uses actual native Qt controls and the OpenAI-compatible image streaming
adapter with synthetic image/capture/HTTP fixtures. Owning tests separately cover
real Qt event-loop lifecycle with fake camera/session/sink objects and GDI resource
fixtures. No physical screen/camera/audio, private avatar, real configured provider
or existing user data is exercised. Final results belong in `STATUS.md`.

Monitor capture exclusion requests and reads back owned-window affinity. Readback
does not establish physical GDI exclusion or other screen-recording backends;
unavailable exclusion displays a visible notice. Physical capture, camera hotplug,
DPI/multiple-monitor behavior and packaged device operation remain acceptance gates.

Conversation routing and fresh inspections attached to chat turns are documented
in [native chat vision](native-chat-vision.md). Private reflection now receives
admitted current/recent observations with source and expiry leases. The independent
default-off **Visual commentary** control requires Voice and uses the saved
`visionFilter` slot to admit a relevant source-bound moment from actual conversation.
Typing, source changes, last-monitor closure and expiry fence late decisions and
speech. Commentary enters assistant history only after owned playback acknowledgment;
it creates no synthetic user message or assumed memory evidence. See
[visual reflection and commentary](native-vision-commentary.md) for its dedicated
fixture commands and limits. Current build/source-frozen evidence belongs in
`STATUS.md`; these instructions do not establish physical or release acceptance.
Source selections/advanced vision settings are not persisted yet. Evidence-backed
memory, Foto/PAP, complete managed setup and clean Windows installer acceptance
remain unfinished.
