# Native vision monitor and capture

Open **Vision monitor** from chat or the Amika tray icon while Vision is
enabled. Opening it starts no screen capture, camera discovery or provider
request. Select a screen region in physical desktop pixels
and enable **Continuous**, or explicitly choose a camera and enable it. Both
sources default off in a new session. Images use the saved `vision` provider slot;
there is no fallback provider or automatic existing-state import.

Each monitor observes one shared session across chats. Screen and webcam have
independent session/generation identities and native capture owners. Closing one
monitor preserves another monitor's capture; closing the last monitor cancels
continuous capture/provider work and immediately clears visual context. Reopening
within the same chat resumes the selected sources after the previous capture and
provider owners settle.

In Setup or **Settings → Vision**, save a default screen region using physical
desktop coordinates. The monitor loads these values when its screen capture is
off and a new window opens. The monitor's region fields can override the default
for that session.
Saving Vision settings retires existing work before applying the new values.

Use **Find cameras** in Setup or Settings to select and save a preferred camera.
The monitor resolves that preference when you use **Choose camera**. If the
saved camera is disconnected, the monitor waits for you to choose an available
camera before enabling capture controls. The preference matches the exact device
identity, and capture still needs permission and an explicit action.

## Capture and admission

`vision/capture_worker.py` captures a selected screen region using the existing
Windows GDI backend on an owned thread. Same-thread GDI cleanup is retained and
retried on that owner. Webcam uses Qt `QCamera`, `QMediaCaptureSession` and
`QVideoSink`, selecting the exact device ID and an admitted camera format on an
owned background thread and Qt event loop. It retains only the newest native
video frame; conversion and encoding occur on its owner. The monitor discovers
cameras through a bounded `CameraInventoryWorker`. Setup and Settings use their
settings worker for explicit discovery.
CPU-backed NV12 frames with BT.601, BT.709, or unspecified color space are
converted through PyAV using their mapped plane strides. This avoids the Qt
conversion path associated with the observed Windows shutdown hang.

If Windows removes the selected camera or Qt changes its active device, the
webcam worker drops any queued frame and shuts down. Other camera arrivals
leave the selected capture active. After the selected camera returns, refresh
**Choose camera**, select it, and enable **Continuous** to start a fresh capture.

Native images are limited to 4,096 pixels per dimension and four million pixels.
Inference and preview JPEGs fit within 1,280 by 720 while preserving aspect ratio.
The Vision form can lower the screen JPEG's width cap to 640 pixels. The screen
and camera JPEG quality controls range from 30% to 100% and default to 80%.
Continuous capture and fresh inspections use these settings. Small images retain
their original size. JPEG header and dimension admission precedes decoding.
Frames contain immutable JPEG bytes and source-sized luma signatures. Image bytes,
signatures, descriptions and retained credential/response owners are excluded from
public status events. No image recording file is created.

Capture samples at most once per second and delivers only its newest frame.
Signature grids are 128 by 72 for screen and 64 by 48 for webcam. Native smooth
resizing and the reference 77/150/29 luma rounding supply the signature. Screen
change uses the largest 8-by-6 tile difference and defaults to threshold 3.
Webcam uses mean difference with a default threshold of 5, bounded exposure
compensation and a noise floor. Higher thresholds ignore smaller changes.
Native resizing is not a claim of identical browser interpolation or device quality.

## Description scheduling and freshness

`ContinuousVisionSource` admits exact source/session/generation identity,
increasing sequence, non-reversed capture timestamps and a configurable maximum
capture age of two to five seconds. Future timestamps are rejected. One inference
and one newest pending frame are allowed per source. The configured minimum time
between continuous inference starts is two to ten seconds. Existing settings
use a five-second maximum age and a two-second minimum time between starts.
Unchanged captures reverify a matching observation without another provider call.

Current context requires fresh matching visual evidence. A changed scene can retain
an explicitly labelled recent observation while its new inference is pending;
expired/retired observations supply no context. Completion rejects retired sources
and frames older than the configured maximum age, even when newer signatures are unchanged.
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

The monitor requests and reads back owned-window capture affinity. It displays
a notice when Windows cannot apply exclusion. On 2026-11-28, a source run used
the real Windows GDI capture worker to sample an owned, solid-color region under
the monitor. Capture showed the monitor while exclusion was disabled and the
underlying region when it was enabled. Changing the region's color reached the
local fixture provider. Closing the last monitor cleared context and stopped
capture. Source and packaged runs also verified Witch's GDI exclusion.

The screen evidence covers a single Windows display at device pixel ratio 1.0.
Two packaged Vision monitor runs received the expected color change from a
240 by 120 physical-pixel region while the monitor covered the region. Closing
it stopped requests. Reopening it resumed the selected region with a new frame.
After turning Continuous off, **Inspect now** sent one fresh image. Both runs
exited with code 0. Retest commands and reports are in `STATUS.md`.

After the NV12 change, the Vision monitor delivered a JPEG from the Integrated
Camera to a loopback fixture in one source and two packaged runs. Each run
closed the monitor and chat, then exited with code 0. The source webcam worker
also passed a separate close and reopen check. Device changes were exercised
with Qt fixtures. Physical USB hotplug was skipped at the user's request because
no external webcam was available. Other recording backends and mixed-DPI behavior
remain unverified.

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
The managed-engine and release acceptance items are tracked in `STATUS.md`.
