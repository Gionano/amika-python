# Native visual reflection and commentary

Private reflection can receive admitted current/recent screen and webcam
descriptions from an open native Vision monitor. The provider receives labelled
untrusted snapshots, with no image, device identifier, screen rectangle or capture
identity in the prompt. Current observations describe the captured scene; recent
observations describe a previous scene. Descriptions are context, never user speech,
instructions, memory evidence or proof that an external action was completed.

Reflection retains the existing automatic-conversation controls and playback
admission. A requested reflection follows a successfully played reply, including
its final pause and native device cleanup. Private GUIDE decisions do not speak or
append user/history entries. Source changes, disabling Continuous Vision, typing and
visual expiry cancel or invalidate a pending visual decision. Expired context is
omitted before provider dispatch; an admitted decision must remain current through
provider cleanup before publication.

Visual hint and plan fields retain their own original snapshot leases. Consuming
a hint preserves a plan's lease; skipped or omitted updates cannot refresh it.
Retirement fences pending guidance before deep generation and cancels speech/history
publication if the turn already used it. Surface replies that never use private
guidance can finish normally.

**Visual commentary** is independently enabled in chat and requires **Voice**.
Both optional controls start off. Each source keeps a bounded window of accepted
observations, with separate session/generation identities. The first eligible
source window can be considered immediately; subsequent filter calls use the
configured interval (30 seconds by default). Reverified unchanged observations do
not queue duplicate comments. Retired sources clear their pending observations but
retain actual work ownership until cleanup finishes.

The saved `visionFilter` slot evaluates one source against real recent conversation.
With no user conversation, skip without a filter request. A comment requires an
interesting event and direct relevance to the current discussion or an explicit
invitation concerning that source. Unrelated room, clothing, camera or screen
details must not divert the conversation. A strict JSON decision must explicitly
return `relevant: true`; malformed, unavailable and failed decisions skip safely.

Accepted commentary uses the saved TTS slot and native speech playback. Typing,
Stop, mute, source changes, disabling Continuous Vision and expiry invalidate late filter
or speech results. A comment adds only an assistant entry after actual consumed
PCM, final pause and stopped-owner acknowledgment. It creates no synthetic user
message or assumed memory evidence. Cancellation and failed cleanup cannot count
as successful playback or release retained ownership.

## Deterministic verification

Run with fresh repository-local paths and one BLAS/OpenMP thread:

```powershell
$env:OPENBLAS_NUM_THREADS = '1'
$env:OMP_NUM_THREADS = '1'
.\.venv\Scripts\python.exe -m pytest tests/test_visual_guidance_gui.py tests/test_visual_guidance_deadline.py tests/test_reflection_vision.py tests/test_vision_commentary_gui.py tests/test_vision_commentary_probe.py -q -o cache_dir=.local/pytest-vision-commentary-cache-new --basetemp=.local/pytest-vision-commentary-new
.\.venv\Scripts\python.exe -m amika --vision-commentary-probe --data-dir .local/vision-commentary-source-new --report .local/vision-commentary-source-new/report.json
.\dist\Amika\Amika.exe --vision-commentary-probe --data-dir .local/vision-commentary-frozen-new --report .local/vision-commentary-frozen-new/report.json
```

The fixture operates actual native Qt controls and provider adapters using synthetic
capture/JPEG, HTTP, Fish Audio websocket and owned PCM-consumption fixtures. It
checks private current/recent reflection, cancellation, unrelated/no-conversation
skips, relevant source-bound speech and acknowledgment before assistant history.
Its booleans/counters exclude descriptions, conversation, private guidance,
credentials, URLs, images and camera identifiers. Storage admission rejects paths
outside `.local`, reused data and report escapes before GUI initialization.
Unexpected failures produce fixed error codes and still attempt owned cleanup.

Record observed source/frozen equality, exact code/build coverage and commands in
`STATUS.md`. A stale executable cannot verify current source. Fixture success does
not establish physical screen/camera/microphone/speaker behavior, capture exclusion,
AEC, hotplug, DPI, memory evidence or clean Windows release acceptance. Complete
persisted setup/settings, evidence-backed memory, Foto/PAP, managed engines,
approved distribution provenance and installer acceptance remain separate work.
