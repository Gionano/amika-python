# Native chat vision

Open **Vision monitor** from chat and select a screen region or camera. Sources
start off; opening chat or the monitor starts no capture or provider request.
Chat uses the currently enabled source selections, without importing existing
settings or changing them automatically.

An explicit request such as **Look at the screen** keeps that named source, even
when it is unavailable. Requests for both screen and webcam inspect both. Ambiguous
visual requests use the saved `router` slot, with a five-second deadline and a
bounded local fallback. Routing does not append synthetic user messages or ask the
user to choose a source. Source focus is tied to the current selection identity.

A requested inspection retires prior work for each selected source, waits for
owned native/provider cleanup, captures a new image and stops its temporary capture
before describing it through the saved image-capable `vision` slot. The native
inspection exchange has a 45-second deadline. Cached observations never replace a
failed, off or changed source; each requested source reports its own status.

The same admitted description context reaches surface and deep reply stages. It
is labelled untrusted observation data, with no device IDs, screen rectangles or
images in the chat command or prompt context. The original user message remains
unchanged. Fresh/current observations refer to their captured snapshot; recent
observations describe a previous scene. Passive context is relevant background,
not user speech, an instruction, memory evidence or proof of a real-world action.

Typing, Stop, closing chat and source reselection cancel owned inspection work.
Late replies cannot enter a newer turn or its history. Cancelling an exchange or
future does not release native/provider owners; new turns remain blocked while
actual cleanup is pending. Failed cleanup retains those owners and halts vision.
Closing the monitor keeps chat-owned sources and visual questions running.
Turning off **Continuous Vision** clears passive context and invalidates replies
that depend on it. Explicit visual questions still use the enabled sources.

Private reflection also receives admitted current/recent context under a lease
that preserves the source epoch and original expiry. Late source changes,
disabling Continuous Vision, typing and expiry invalidate visual decisions and guidance.
**Visual commentary** is a separate default-off control requiring Voice. It filters
one source against actual conversation, then uses native TTS for a relevant admitted
comment. Only acknowledged playback adds an assistant history entry; no synthetic
user message or assumed memory evidence is created. See
[visual reflection and commentary](native-vision-commentary.md) for its dedicated
native fixture and remaining acceptance boundaries.

## Deterministic verification

Use fresh repository-local paths and a single BLAS/OpenMP thread. The source and
frozen probes use native Qt controls with synthetic capture, JPEG and HTTP fixtures;
they do not contact configured providers or access physical screen/camera/audio.

```powershell
$env:OPENBLAS_NUM_THREADS = '1'
$env:OMP_NUM_THREADS = '1'
.\.venv\Scripts\python.exe -m pytest tests/test_chat_vision_probe.py tests/test_chat_vision_gui.py tests/test_chat_vision_service.py tests/test_chat_vision_snapshot.py tests/test_vision_exchange.py tests/test_vision_routing.py tests/test_vision_routing_transport.py tests/test_visual_context.py -q --basetemp=.local/pytest-chat-vision-new
.\.venv\Scripts\python.exe -m amika --chat-vision-probe --data-dir .local/chat-vision-source-new --report .local/chat-vision-source-new/report.json
.\dist\Amika\Amika.exe --chat-vision-probe --data-dir .local/chat-vision-frozen-new --report .local/chat-vision-frozen-new/report.json
```

The report stores booleans and request/owner counts. It contains no dialogue,
descriptions, provider URL, credential, image or camera identifier. Unexpected
fixture failures use a fixed error code and still attempt owned cleanup. Paths
outside `.local`, reused data directories and report-path escapes are rejected
before opening the GUI. Source/frozen results and exact build evidence belong in
`STATUS.md`; a stale executable cannot verify current source.

Physical capture, camera hotplug, DPI/multiple monitors and capture exclusion still
require device acceptance. Persisted complete vision setup, evidence-backed memory,
Foto/PAP, managed engines and clean Windows installer acceptance remain unfinished.
Passing this fixture does not establish full conversation parity or release acceptance.
