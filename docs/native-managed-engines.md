# Native managed engines

Open **Settings → Local engines** or **Manage local engines…** on Setup's PAP
or Memory page. A background worker checks the storage folder and free space
without downloading files, installing models or contacting a provider. Select
an engine and choose **Review setup** to check the hardware, file destinations,
sizes, SHA-256 digests, licenses and any blockers. One checkbox accepts all
listed licenses for this plan. A separate checkbox approves downloads.
Reviewing a different plan clears both approvals. Engine review and installation
leave provider and avatar drafts unchanged.

The prototype bundles the SHA-256-pinned schema-4 catalog in
[assets/managed-engines.json](../assets/managed-engines.json). Its 16 download URLs
use `https://buckets.amika-is.me/v1`. Users only need public HTTPS access. Keep
R2 upload credentials on the publisher's machine. Anyone with an object URL
can download it. Review distribution rights separately before a release.

| Plan | Files | Download bytes | Required free space at review |
| --- | ---: | ---: | ---: |
| sd.cpp Vulkan | 5 | 12,107,599,099 | 34.4 GiB |
| sd.cpp CUDA 12 | 6 | 12,990,553,019 | 39.3 GiB |
| ComfyUI portable | 11 | 17,267,275,791 | 54.4 GiB |

Vulkan uses `master-1348-d0c29f3`. CUDA 12 and cudart retain the
`master-1010-bb6a0cc` build. Both image engines share the diffusion model and
VAE. Each plan shows the full download estimate before cache reuse.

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
- The prototype includes the [reviewed ComfyUI contract](../assets/managed-comfyui-candidate.json)
  for portable CPython 3.13, the GGUF node, two wheels and the associated
  license files. The two embedded wheel license links follow their mirrored
  archives. Setup selects the installation only after an owned startup and
  shutdown. PAP connects only to the process it owns. A real installation
  from R2, restart and GPU generation still need verification.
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

## Installer and folder selection

Fresh Windows Setup defaults to **Amika core only**. Selecting sd.cpp or ComfyUI
reveals **AI Models Storage Folder** and available drive space. BGE remains
unavailable until its catalog and bootstrap are approved. The installer ships
only the core. Prototype and release builds use separate data folders.

An [upgrade](native-updates.md) with a registered installation and an existing
`Amika.exe` reuses its directory and skips both optional selection pages.
Pending component reviews remain available in **Settings → Local engines**.
Updating Amika does not approve an engine download.

For interactive installs with optional selections, Setup saves the choices in
`pending-installer-components.json` in Amika's data folder and automatically
runs `--component-setup-only` before **Finish**. Core-only and silent installs
skip this step. Review the proposed folder and GPU variant, then approve each
eligible plan separately. **Review next component** switches between selections.
**View summary** shows each result. Use **Back to review** to make changes or
**Return to installer** to finish. Launching from **Finish** after this step
uses `--after-component-setup` to avoid opening the same review twice.

| Component Setup exit code | Result | Next step |
| --- | --- | --- |
| 0 | Installed and verified | Finish setup. |
| 10 | Skipped | Install later in **Settings → Local engines**. |
| 11 | Incomplete | Resume with the original plan and verified files. |
| 12 | Failed | Check the component results and retry after resolving the error. |
| 13 | Invalid or missing handoff | Check the storage folder and review the selection again. |

The core stays installed for every optional component outcome. In **Local
engines**, select **Edit** under **Model storage** and check the free space
shown for the new drive. Use a dedicated local folder. Drive roots, network
paths, system folders, links and junctions are unsupported. **Save folder** or
an approved installation commits the selection for all managed engines.
Changing folders clears the review and its consent. **Use default** followed by
**Save folder** returns to the application data folder.

## Storage and lifetime

Managed files live under `.engines` in the selected folder. Public settings
store the folder as `engines.storageDir`. An absent or null value uses the
application data folder. Changing this setting leaves existing installations,
downloads and receipts in place. Select the old folder again to use them.
Settings, private credentials and conversation data stay in the application
data folder. Uninstalling Amika leaves external engine folders in place.

Immutable plan snapshots and receipts preserve source metadata and
license identities. Download cache files remain available for independent
provenance checks. Downloads stream in bounded chunks. Resume requests specify
both byte offsets and include `If-Range` when a strong ETag is available.
Amika preserves the partial file if the server ignores the range or changes the
ETag. It checks the complete size and SHA-256 before installation. A new catalog
requires a fresh review. The previous selection stays in place until the new
installation succeeds. Interrupted plans still require their original catalog.
Installation and runtime leases share a writer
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

Selecting all three Qwen model files reduces the ComfyUI disk estimate
from 58,397,671,457 to 27,902,486,081 bytes and leaves 2,019,683,103 bytes of
downloads. The extractor still checks actual expanded size and current free
space for each archive operation. When reviewing a new image engine plan, Setup
credits shared downloads only after checking both size and SHA-256 in the
selected store. It verifies those files again before installation. If a file
has changed or disappeared, review the plan again before retrying.

The install deadline adds a transfer allowance to its 30-minute base using the
reviewed download size at 64 KiB/s, with at most 24 hours of additional time.
Each artifact has a separate deadline of at least two hours and at most 24 hours.
HTTP connection and read timeouts still apply. Choose **Download & Install**
or **Install** when no download remains. During transfer, **Pause** preserves
partial work. Once the worker stops, use **Resume** for paused or pending work
and **Retry** after a failure. **Recover work** checks interrupted work and
requires fresh approval of the recovered plan. Use **Verify files** to check
existing files against the reviewed plan.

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

## Prepare a Cloudflare R2 catalog offline

To verify the current mirror against a local copy, run this from the repository
root in PowerShell. Each source path must match its public object key, including
case. The script only reads the selected files under the staging folder.

```powershell
$base = 'https://buckets.amika-is.me/v1'
$catalog = Get-Content -Raw -LiteralPath assets/managed-engines.json | ConvertFrom-Json
$mappings = foreach ($item in $catalog.components) {
    if (-not $item.url.StartsWith("$base/", [StringComparison]::Ordinal)) { throw 'Unexpected host or prefix' }
    '--map'
    $item.id + '=' + [Uri]::UnescapeDataString($item.url.Substring($base.Length + 1))
}
.venv/Scripts/python.exe -B scripts/build_r2_manifest.py `
  --stage-dir D:\Amika-R2 --base-url $base @mappings `
  --output .local/r2-review/managed-engines.json
if ($LASTEXITCODE -ne 0) { throw 'Catalog verification failed' }
if ((Get-FileHash assets/managed-engines.json).Hash -ne
    (Get-FileHash .local/r2-review/managed-engines.json).Hash) { throw 'Catalog bytes changed' }
```

Use a public HTTPS base URL without credentials, query parameters or fragments.
Each `--map` pairs a catalog ID with one file relative to the staging directory.
Include the base URL's path prefix when placing objects in R2. Unmapped entries
keep their original sources. The builder streams each file through SHA-256,
updates its URL and size, validates the candidate with the native manifest
reader, then replaces the output atomically. It reports object keys, per-plan
download totals and the candidate catalog digest. A mirrored wheel must match
the reviewed bytes and keep its filename. For a new version, review the version
metadata and its bootstrap contract before building the new catalog. Use a new
prefix to avoid changing files needed by existing installations.

This command makes no network requests and leaves the bundled catalog unchanged.
Review the object bytes, license terms, hosting rights and catalog digest before
publication. Publishing files and updating the application's pinned catalog
require separate review. Mirroring files alone cannot enable a blocked BGE
bootstrap contract.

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
The engine probe includes 44 checks, with six covering 7z source proof and six
covering native restart review, original plan identity, unknown-byte preservation,
live/unknown lock rejection and absence of installation replay. Seven cover
semantic contract identity, mandatory bootstrap blocking and actual tiny wheel
metadata/RECORD, target tags, tampering and dependency closure. Seven cover
data-only wheel admission and runtime file projection. The synthetic installer
uses the same fixture capacity for review and the pre-download disk check.
Actual installation still rechecks free space on the selected drive. Optional
environment bootstrap remains unverified.
Restart probes use
synthetic lock metadata; actual terminated-process/guard checks are recorded separately.

The version-4 schema, separate standalone BGE source and remaining environment
receipt gates are described in [managed catalog contracts](managed-catalog-contracts.md).

For manual GUI review with explicit isolated data:

```powershell
.venv/Scripts/python.exe -m amika --data-dir .local/manual-engine-new
```

Select **Manage local engines…**, choose an engine and select **Review setup**.
Downloads require approval of the listed licenses and separate download consent.
Manual downloads and real-engine/device results must be recorded separately.

## Verify the ComfyUI candidate on Windows

The source diagnostic uses the pinned schema-4 candidate and the native
Setup worker. Give it a fresh directory under this repository's `.local` and
three explicitly selected model files. Review prints the remaining downloads
and disk requirement. Exit code 2 means the plan has an admission blocker.

```powershell
$setupData = '.local/comfyui-acceptance'
$modelSources = @(
    'X:/path/to/models/diffusion_models/qwen-image-2.1-UC-Q5_K_M.gguf'
    'X:/path/to/models/vae/qwen_image_2.1_vae_bf16.safetensors'
    'X:/path/to/qwen3vl_8b_int8_convrot.safetensors'
)
.venv/Scripts/python.exe -B scripts/probe_comfyui_setup.py review --data-dir $setupData --models $modelSources
.venv/Scripts/python.exe -B scripts/probe_comfyui_setup.py setup --data-dir $setupData
```

In the Setup window, add those model files and review the plan. Check the
listed licenses and remaining downloads before choosing **Download & Install**
or **Install**. After Setup reports installation, close it and reopen the same data
from a new process. Pass the pinned reference workflow to exercise PAP with a
synthetic image. The command prints the reviewed plan digest, CUDA device names
when present, the output image hash, and the owned shutdown result.

```powershell
.venv/Scripts/python.exe -B scripts/probe_comfyui_setup.py reopen --data-dir $setupData --workflow '../my waipu/workflows/selfie.api.json'
```
