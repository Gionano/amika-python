# Native Foto / PAP

Foto / PAP now has a native Qt control, explicit photo-data selection, bounded
planning, asynchronous providers, durable quota accounting and validated image
publication. It defaults off. Opening chat or enabling the feature starts no
photo provider and reads no selected card or reference image.

## Use the current prototype

1. Open text chat and enable **Photos / PAP** / **Foto / PAP**. Open
   **Take a photo** / **Ambil foto**, or right-click the Amika icon in the
   Windows notification area and choose **Photos / PAP** / **Foto / PAP**.
   Both actions open the same dialog. The tray action is available while chat
   is running and photos are enabled, and opening it starts no photo job.
2. Select a character-card JSON and one reference image. For external ComfyUI,
   also select an API workflow JSON and its mapping JSON, then enter the endpoint.
   The default endpoint is `http://127.0.0.1:8000`; a private LAN address requires
   the explicit LAN checkbox. Select a provider and preset, then **Apply selection**.
3. Enter a scene and choose **Request photo**, or send a recognized typed photo
   request such as `pap dong` in chat. Photo requests use separate native jobs;
   incidental screenshot or ordinary photo text continues through normal chat.
4. Review job state, provider progress, ETA and the native thumbnail. Use
   **Cancel selected**, **Cancel all** or chat **Stop** to cancel work. Closing
   the photo dialog cancels its jobs without joining a worker on Qt's thread.
5. Select a finished job to reopen its saved photo. **Copy** uses the full
   image. **Save As** exports the original format to a new filename.
   **Open folder** opens the existing PAP output directory in Explorer.

Settings and Setup now save the explicit photo paths, provider/preset, limits,
enabled preference and an origin-bound Cloudflare credential. Applying a saved
enabled preference prepares selected data on a worker after prior owners stop;
it generates no image or automatic Cloud fallback. The photo dialog's
**Apply selection** remains a session operation. See [native settings](native-settings.md)
for save/discard/reload and conflict behavior. Managed installation remains
unfinished.
Applying a selection validates the data; provider readiness
is checked when a job starts, before any planner request. An unavailable provider
cannot spend planner work or charge an image submission.

## Planning and provider boundaries

`PapConfig` accepts explicit native fields and supported legacy camelCase fields.
Construction performs no I/O. Defaults retain one queued job, a daily limit of
20, a 60-second cooldown after completion, a 600-second generation budget,
20-second planner budget and 30-second preview auto-hide. Queue size zero still
allows one active job. Zero auto-hide keeps the preview visible.

Presets `cepat`, `kualitas` and `hemat` retain the shared resolution/steps/CFG
settings; `rapide` and `quality` aliases are accepted by the configuration API.
Selected per-provider overrides are validated and immutable. The default
`auto` order is `comfyui`, `comfyui-managed`, `sdcpp`; Cloud never joins that order.

The optional planner uses the existing `planner` provider slot, including its
chat-slot inheritance. It selects only whitelisted scene keys. Captions stay
plain and bounded to 250 UTF-16 units, and avatar emotions are normalized.
Bounded JSON parsing, aliases and edit-distance correction cannot add arbitrary
LLM fragments to an image prompt. The selected card's fixed template supplies
all prompt descriptions. Only explicitly selected reference basenames can be
chosen; no reference folder is scanned. A selected moderation mapping applies
its existing policy without inventing forbidden words. This policy is an API
option; the current dialog has no policy editor.

Malformed or unavailable planning falls back to the selected card's defaults
after request cleanup. Cancellation cannot produce a fallback photo. An
unsettled request, factory or close operation remains owned and blocks
replacement until cleanup succeeds.

External ComfyUI uses validated workflow/mapping snapshots, bounded readiness,
reference upload, `/prompt` submission, progress polling and admitted image
download. Cancellation deletes an owned pending prompt by ID and sends the
rechecked running prompt ID to ComfyUI's interrupt endpoint. Uncertain
submissions stay blocked until recovery establishes their outcome.

Cloudflare is available only through explicit `cloud` selection, using the fixed
`@cf/black-forest-labs/flux-2-klein-9b` model and a selected identity reference.
Its origin-bound credential is resolved from the selected application-data
directory through DPAPI CurrentUser; it is absent from ordinary configuration,
logs and native status. The adapter validates its response and sanitizes image
metadata. A real Cloudflare request has not been verified by the fixture checks.
Managed ComfyUI and sd.cpp use their selected installation receipts. The
default catalog and acceptance gates are recorded in
[native managed engines](native-managed-engines.md).

## Jobs, storage and recovery

Reservations synchronously enforce queue, cooldown and daily limits on the
service loop. The durable daily charge precedes provider submission. Cancelling
a queued reservation releases that reservation; cancelling started work does
not refund its conservative charge. Failed readiness releases admission before
submission. Successful duration samples produce an ETA for the same
preset/provider; absent samples remain **ETA unknown**.

Photo state lives below the explicitly selected application-data directory in
`pap/`. Native pinned storage rejects unsafe replacements and uses DPAPI
CurrentUser authenticated ownership records for quota snapshots and outputs.
Image publication fully decodes admitted PNG/JPEG/WebP data, checks bounds and
publishes an opaque output token tied to the job so publication can be retried
with the same authenticated bytes. Thumbnail decoding and filesystem work run
off Qt's GUI thread. Native status excludes user prompts, selected paths,
credentials, provider bodies and private submission identifiers.

The gallery reads job history and authenticates the selected photo again
before preview, Copy or Save As. Exports preserve the original bytes and
require a new filename. Opening the folder checks the existing directory
and its ancestry on the worker before dispatching Explorer.

Restart preserves quota, cooldown, success-only ETA samples and validated ready
job metadata. Reading a restored image token still requires authenticated
ownership and fresh image validation; unmentioned files are never discovered.
Interrupted unstarted jobs become cancelled. Interrupted started jobs become
uncertain and block new admission. For an external ComfyUI job, open the photo
dialog with the original endpoint configured and choose **Recover interrupted
jobs**. PAP verifies any image already published for the job or reads matched
ComfyUI history using the saved submission identity. Successful recovery keeps
the original job and quota charge. If you cancel an uncertain job first,
recovery can confirm completion without publishing its image.

Old records without a recovery identity and prompts missing from ComfyUI's
available history remain uncertain. Native storage reopens an unchanged
writer lock only after proving the recorded process exited.

For a managed ComfyUI job, the same recovery action waits for proof that the
recorded process exited. It can adopt an authenticated PAP copy or recover
the first complete standard SaveImage PNG from that run's exact output
directory. The embedded workflow must match the submitted nodes and inputs.
If the process stopped before saving an image, PAP closes the job as failed
and retains its original quota charge. A cancelled job is closed without
publication once its process exits. Recovery uses the saved files in place.

The ready caption is displayed as photo content. It is not synthesized speech,
acknowledged playback or memory evidence. Generation success alone does not
claim that the caption was spoken.

## Deterministic verification

Use fresh repository-local paths. These checks create synthetic images and
mock HTTP/planner responses, never inspect existing user state, contact a
configured real provider or install an optional model:

```powershell
$env:OPENBLAS_NUM_THREADS = '1'
$env:OMP_NUM_THREADS = '1'
$env:QT_QPA_PLATFORM = 'offscreen'
$env:TEMP = Join-Path (Get-Location) '.local/tmp'
$env:TMP = $env:TEMP
New-Item -ItemType Directory -Force -Path $env:TEMP | Out-Null
.\.venv\Scripts\python.exe -m pytest tests/test_pap_config.py tests/test_pap_contracts.py tests/test_pap_intent.py tests/test_pap_planner.py tests/test_pap_workflow.py tests/test_pap_providers.py tests/test_pap_storage.py tests/test_pap_jobs.py tests/test_pap_job_recovery.py tests/test_pap_runtime.py tests/test_pap_gui.py tests/test_pap_chat.py tests/test_pap_probe.py -q -p no:cacheprovider --basetemp=.local/pytest-pap-new
.\.venv\Scripts\python.exe -m amika --pap-probe --data-dir .local/pap-source-new --report .local/pap-source-new/report.json
```

After rebuilding the prototype, the same fixture entrypoint is available frozen:

```powershell
.\dist\Amika\Amika.exe --pap-probe --data-dir .local/pap-frozen-new --report .local/pap-frozen-new/report.json
```

The native probe exercises lazy controls, explicit selected data off Qt,
typed routing, bounded planning/defaults, native reservations, quota persistence,
validated thumbnails, cancellation and scoped remote cleanup. Its report keeps
`provider_fixture` and `image_fixture` true, and real generation, managed-engine,
full-parity and release acceptance false. Running a frozen fixture proves that
path in the built artifact, not a clean-machine install or real ComfyUI/Cloud
generation. Current commands/results, source/frozen comparison and build
evidence belong in [STATUS.md](../STATUS.md).
