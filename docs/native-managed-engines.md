# Native managed engines

Setup's PAP and Memory pages and general Settings expose **Manage local engines**.
Opening this dialog performs no download, hardware query, model installation or
provider request. **Review plan** obtains hardware and disk evidence on a worker,
then displays component identities, destinations, sizes, SHA256 digests, licenses
and admission blockers. Installation requires explicit download consent and
acceptance of every exact license in that plan. Reviewing another plan clears
consent. Engine review and installation do not modify provider or avatar drafts.

The bundled catalog is metadata copied from the read-only migration reference,
admitted against an exact source hash. It includes PAP runtime/model candidates;
it is not an approval to redistribute their downloaded binaries or weights.
Catalog parsing supports reference versions 1 and 2, native version 3 flat
catalogs, and version 4 contracts. Version 4 can bind the bundled Amika BGE
service and its MIT terms. Setup verifies and displays that license from the
bundled bytes. The application never discovers a system Python interpreter or
uses frozen Amika as an interpreter for venv/pip.

## Current gates

- sd.cpp has an admitted installation and owned-process provider path. CUDA12
  requires NVIDIA evidence and the matching runtime libraries; Vulkan requires
  explicit compatible device evidence when the executable is prepared. Native
  fixture output does not establish real-model generation or physical GPU parity.
- The default ComfyUI catalog reports `COMFYUI_DEPENDENCY_CATALOG_REQUIRED`
  and `COMFYUI_BOOTSTRAP_UNAVAILABLE`. Reviewed schema-4 contracts for the
  supported CPython 3.13 portable layout can use the managed Setup and PAP
  path. Setup selects the installation after an owned startup and shutdown.
  PAP connects only to the process it owns. The
  [schema-4 ComfyUI candidate](../assets/managed-comfyui-candidate.json) is
  available for explicit development review. Final Setup installation and
  release provenance review remain activation gates.
- BGE requires separate managed CPython, packages, model files and service
  catalogs. The reference setup's system-Python and live pip/model bootstrap are
  not a native release strategy. Missing catalogs are explicit blockers, and
  `MEMORY_BOOTSTRAP_UNAVAILABLE` prevents role-labeled artifacts from claiming a
  usable environment. The required contracts are documented in
  [managed catalog requirements](managed-catalog-requirements.md).
- Python ZIP extraction has bounded member preflight and independently derives
  receipt content from the original pinned cache. The owned 7z path independently
  extracts a fresh proof tree from that source using a separately pinned raw
  extractor artifact. Exact file hashes and directory ownership must match the
  receipt. Unsupported archive layouts fail safely; ZIP64 requires separate admission.
- No real optional downloads, new model license acceptance, physical audio/GPU
  acceptance or clean Windows installer acceptance are established by fixtures.

## Storage and lifetime

Managed files stay beneath the explicitly supplied application data root in
`.engines`. Immutable plan snapshots and receipts preserve source metadata and
license identities. Download cache files remain available for independent
provenance checks. Downloads stream in bounded chunks and use identity-bound
partial records; valid range responses resume, and incorrect sizes/hashes do not
become admitted installations. Installation and runtime leases share a writer
lock. Unknown or changed bytes survive recovery and cleanup.

For a supported schema-4 ComfyUI catalog, select **Add local model files** for
each source folder, then review the plan. Setup matches the selected diffusion,
VAE, and text encoder by exact size and SHA256. The plan identifies which models
it will reuse and shows the remaining download and disk estimate. Installation
rechecks the hashes, copies the models into the managed tree, and retains their
catalog identities. The source files and their paths are absent from persisted
plans and receipts. Reopen verifies the managed copies. An interrupted copy
requires reselecting its source. A complete verified copy counts toward the
current disk requirement on retry.

Selecting all three Qwen model files reduces the candidate's disk estimate
from 58,397,671,457 to 27,902,486,081 bytes and leaves 2,019,683,103 bytes of
downloads. The extractor still checks actual expanded size and current free
space for each archive operation. Setup also reuses exact blobs already in its
managed download cache.

The install deadline adds a transfer allowance to its 30-minute base using the
reviewed download size at 64 KiB/s, with at most 24 hours of additional time.
Each artifact has a separate deadline of at least two hours and at most 24 hours.
HTTP connection and read timeouts still apply. To resume an interrupted download,
wait for the worker to exit and select **Install reviewed plan** again with the
same reviewed plan and consent.

7z admission requires sufficient current free space for the listed expanded
content and a fixed reserve. It repeats strict preflight and source extraction
inside a new owned `.engines/proofs` workspace, so admission can require substantial
disk space and time. A durable proof lock blocks every store owner while process
exit or exact cleanup remains uncertain. Failed admission does not authorize
launch. These paths are verified with deterministic extractors and tiny synthetic
archives; the actual portable ComfyUI archive remains an independent check.
Abrupt process death can leave a stale proof lock. The explicit installer recovery
action is available before a plan has been reviewed. **Recover interrupted work**
checks dead-owner lock metadata on a worker, then restores the canonical pending or
selected plan with current hardware/disk blockers. This review clears download and
license consent. It neither downloads nor republishes installation files nor
launches an engine. A reviewed plan retains its existing inspection/recovery actions.

Recovery preserves live, malformed, replaced and unrecognized lock bytes, plus all
inert proof/staging files. A non-inherited native guard is removed by Windows when
its process dies; failed closes retain guard and path ownership until retry succeeds.
Unknown guard nodes or legacy recovery markers that do not prove a dead owner remain
blocking diagnostics. Cancelling or closing the dialog fences late review results.

Admitted work records an explicit pending-plan pointer; completed selection
records its canonical plan separately. A new review reads these pointers rather
than scanning model directories. It preserves the original plan digest while
showing fresh hardware/disk evidence. Changed evidence can block installation
without hiding read-only inspection or recovery. Installation rechecks current
disk space before downloading. Bounded before/after JSON intents recover known
initial or update prefixes while preserving unrelated transaction bytes.

The dialog runs filesystem, network, hardware and extraction work outside Qt's
GUI thread. Cancellation and deadlines retire UI publication while retaining
actual workers and process/file owners until exit is confirmed. Explicit recovery
does not activate a provider or replay a photo request. Closing the dialog cancels
work; the host retains unfinished cleanup and prevents opening another owner.

Each native child starts suspended, enters a separate Windows kill-on-close Job,
and resumes only after ownership admission. Bounded pipes and handle-based exit
checks include descendants. Stopping one engine never closes Amika's application
Job and never searches for external processes by PID/name. sd.cpp re-admits exact
installed bytes before every command and holds file/runtime leases through exit.
Failed admission-context cleanup retains its concrete native resources for retry.
A consumed context generator cannot establish successful cleanup on a second exit;
an ownerless cleanup failure stays blocked.
Preparation has a separate bounded five-minute default for large receipt hashes;
the existing external-provider health deadline and generation deadline remain.

## Reproduce fixtures

Run from this repository on Python 3.11 x64 with the pinned development environment:

```powershell
$env:OPENBLAS_NUM_THREADS='1'
$env:OMP_NUM_THREADS='1'
$env:QT_QPA_PLATFORM='offscreen'
$env:TEMP=Join-Path (Get-Location) '.local/tmp-engine-check-new'
$env:TMP=$env:TEMP
New-Item -ItemType Directory -Force -Path $env:TEMP | Out-Null
.venv/Scripts/python.exe -m pytest tests/test_engine_manifest.py tests/test_engine_plan.py tests/test_engine_hardware.py tests/test_engine_download.py tests/test_engine_archive.py tests/test_engine_store.py tests/test_engine_install.py tests/test_engine_process.py tests/test_engine_runtime.py tests/test_engine_settings_form.py tests/test_engine_settings_window.py tests/test_pap_managed_providers.py tests/test_pap_managed_deadline.py tests/test_engine_probe.py tests/test_engine_probe_cli.py -q -p no:cacheprovider --basetemp=.local/pytest-engine-check-new
.venv/Scripts/python.exe -m amika --engine-probe --data-dir .local/engine-source-new --report .local/engine-source-new/report.json
dist/Amika/Amika.exe --engine-probe --data-dir .local/engine-frozen-new --report .local/engine-frozen-new/report.json
```

Choose fresh `.local` paths for each run. The probe uses synthetic hardware,
HTTPS transport and tiny archives/model bytes. Source and frozen JSON reports
must match exactly. Automated tests do not contact real AI/download endpoints.
The engine probe includes 36 checks, with six covering 7z source proof and six
covering native restart review, original plan identity, unknown-byte preservation,
live/unknown lock rejection and absence of installation replay. Six more cover
semantic contract identity, mandatory bootstrap blocking and actual tiny wheel
metadata/RECORD, target tags, tampering and dependency closure. These are metadata
and byte-admission fixtures; optional environment bootstrap remains unverified.
Restart probes use
synthetic lock metadata; actual terminated-process/guard checks are recorded separately.

The version-4 schema, separate standalone BGE source and remaining environment
receipt gates are described in [managed catalog contracts](managed-catalog-contracts.md).

For manual GUI review with explicit isolated data:

```powershell
.venv/Scripts/python.exe -m amika --data-dir .local/manual-engine-new
```

Select **Manage local engines**, then **Review plan**. Actual optional downloads
begin only after the exact displayed license/download consent is supplied.
Manual downloads and real-engine/device results must be recorded separately.

## Verify the ComfyUI candidate on Windows

The source diagnostic uses the pinned schema-4 candidate and the native
Setup worker. Give it a fresh directory under this repository's `.local` and
three explicitly selected model files. Review prints the remaining downloads
and disk requirement. Exit code 2 means the plan has an admission blocker.

```powershell
$setupData = '.local/comfyui-acceptance'
$modelSources = @(
    'D:/AmikaMigration/cu-offline-20261127/models/diffusion_models/qwen-image-2.1-UC-Q5_K_M.gguf'
    'D:/AmikaMigration/cu-offline-20261127/models/vae/qwen_image_2.1_vae_bf16.safetensors'
    'D:/qwen3vl_8b_int8_convrot.safetensors'
)
.venv/Scripts/python.exe -B scripts/probe_comfyui_setup.py review --data-dir $setupData --models $modelSources
.venv/Scripts/python.exe -B scripts/probe_comfyui_setup.py setup --data-dir $setupData
```

In the Setup window, add those model files and review the plan. Review the
listed licenses and remaining downloads before choosing **Install reviewed
plan**. After Setup reports installation, close it and reopen the same data
from a new process. Pass the pinned reference workflow to exercise PAP with a
synthetic image. The command prints the reviewed plan digest, CUDA device names
when present, the output image hash, and the owned shutdown result.

```powershell
.venv/Scripts/python.exe -B scripts/probe_comfyui_setup.py reopen --data-dir $setupData --workflow '../my waipu/workflows/selfie.api.json'
```
