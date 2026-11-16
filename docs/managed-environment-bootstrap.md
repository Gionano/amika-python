# Offline embedded environment prototype

`setup/engine_environment.py` derives an immutable environment recipe from a
validated bootstrap contract and explicitly selected CPython ZIP/wheel bytes.
The embedded archive has a fixed flat runtime layout. Its nested stdlib ZIP is
bounded and checked for unsafe/import-hook entries. Complete wheel admission,
metadata and dependency closure precede any copy. No pip, venv, entry point or
downloaded interpreter runs during derivation or materialization.

The fresh tree contains `runtime/` and `site/`. Wheel roots and supported
`.data/purelib`/`.data/platlib` entries map into `site/`. Supported `.data/data`
members map into `runtime/` with separate per-distribution ownership. Their
paths, ZIP modes, executable/archive signatures and suffixes are checked before
copying; scripts, headers, executable data, Windows aliases, links and import
hooks remain rejected. Data cannot replace a CPython file or another wheel's
file/directory. Generated
`python311._pth` contains only `python311.zip`, `.`, and `../site`, with no
`import site`. Installed RECORDs are deterministically reconstructed from the
exact admitted wheel members and their final paths. Original source identities
remain part of the recipe; generated output hashes alone are insufficient proof.

The wheel byte gate accepts reviewed Core Metadata versions through 2.5.
`Dynamic` is informational in wheel metadata: bounded, version-appropriate field
names are checked, while actual requirements, Python constraints and extras are
validated from the pinned wheel. Repeated requirements remain preserved.
Metadata 2.5 import declarations require valid dotted identifiers and the optional
`private` modifier; ambiguous name/namespace declarations and an explicit empty
import name contradicted by Python members are rejected. No declared module is
imported by wheel admission.

Materialization creates an exclusive stage and returns a copy-only receipt plus
its concrete stage owner. It never selects an engine. Public read admission and
whole-tree leases require the original selected inputs and independently
reconstruct provenance. Read leases hold sources, destination files and their
ancestry. Only the live original stage owner can delete proven stage bytes;
receipt replay cannot authorize deletion. Unknown or replaced bytes survive.
Cleanup failures retain concrete owners for explicit retry.

`setup/engine_bootstrap.py` reconstructs that recipe and launches only its
admitted `runtime/python.exe`, using `-I -S -B` and the registered standalone
verifier. The request binds contract, recipe, complete tree, Python identity,
distribution inventory and exact import origins. Request/cache/TEMP paths are
explicit and separate from the environment. Cache/TEMP roots must be fresh.
Only fixed Windows paths, isolated cache paths, offline flags and bounded thread
settings enter the child's environment; ambient provider credentials and Python
configuration are omitted.

The parent holds independent complete environment/source, request and verifier
leases through actual child exit, native Job termination, stream drain and handle
cleanup. Interrupted startup, execution or cleanup carries a concrete retained
process owner. Child `cleanup_confirmed` covers its own pins; it does not prove
that background native work stopped. The parent admits a runtime verification
receipt only after complete owned cleanup, exact bounded response matching and
fresh source/environment re-admission. This receipt does not activate an engine.

Data-bearing requests use schema version 2. They bind the explicitly selected
original CPython ZIP's path, size and hash, its complete flat runtime catalogue,
and each wheel's exact data paths. The standalone verifier independently checks
that ZIP's local/central records and decompressed bytes, accounts for the fixed
generated `_pth`, and checks that Python and wheel data partition the runtime.
Only exact declared `../runtime/` RECORD rows may cross out of `site/`; they must
match the installed data bytes and executable-data policy. Original ZIP pins
remain held through imports and cleanup. Requests and recipe digests without
wheel data retain their existing format.

Installer metadata reads and writes retry only transient Windows transaction
handle-acquisition failures for at most 250 ms. Reads, validation, close and
cleanup errors still fail; a denied handle never proves that a transaction is
absent. Parent pins remain held during retry, and unrecognized bytes survive.

`setup/engine_verify.py` is standalone stdlib Python. It checks the entire tree,
installed METADATA/RECORD ownership, actual native x64 process architecture,
CPython 3.11 patch/ABI, startup flags, path configuration and controlled import
origins. It repeats identity, path, origin and inventory checks after imports.
The owning parent bounds runtime and output. No model is loaded by verification.

`setup/engine_resources.py` exports only the registered BGE service and verifier
sources, without importing them. The directory bundle carries their exact source
bytes under `assets/managed-runtime/`; the build audit checks both hashes.
Exported verifier bytes are an intentional temporary resource: its exact owner
cleans them after command cleanup. Requests, cache outputs and control directories
are preserved. Optional ML libraries and model weights remain outside the core
bundle.

`setup/engine_bge_launch.py` accepts a BGE runtime receipt issued in the same
process and re-admits the exact source archives and environment tree on the
owning worker. It pins the reviewed model files through
`setup/engine_bge_model.py`, writes an exact model manifest, and exports only the
registered service script whose size and SHA256 match the review. The explicit
work root holds fresh cache and TEMP paths. One deadline covers admission and
child readiness. The service binds an exclusive IPv4 loopback socket and
announces its port, revision and device with a per-launch token on its own
stdout. The returned owner reports root liveness and stops its Windows Job
before releasing any input leases. Failed cleanup keeps the exact owner for retry.

## Verification limits

The integrated archive/copy/parent/child regression uses tiny deterministic
artifacts and explicitly mocked interpreter identity, imports and process results.
Separate native tests exercise file sharing, owned subprocess reads, process
interruption and retained cleanup. The development interpreter rejects the
synthetic environment before its fixture package executes. These checks do not
establish that the acquired candidate interpreter or optional packages run.
The inert data diagnostic gives its original stage owner a ten-second cleanup
retry budget. Native fixture checks allow expected successful cleanup to retry;
permanent refusal, unknown bytes and injected close failures still retain owners.

The launch integration fixture uses a simulated child and native file leases.
A separate Windows Job test runs the standalone service with a fake encoder and
checks its actual loopback health endpoint. The source and frozen engine probes
reject using a copy-only receipt for launch. The earlier Windows candidate run
verified all six imports in the separate CPython 3.11.9 runtime. The updated
local candidate rebinds the service bytes and re-derives the same environment
tree from its 40 pinned wheels. See [STATUS](../STATUS.md) for the two reports.

The shipped version-2 catalog still reports `MEMORY_BOOTSTRAP_UNAVAILABLE` and
`COMFYUI_BOOTSTRAP_UNAVAILABLE`. The installer can trial-start an admitted BGE
plan, confirm shutdown, and publish its selection. When the trusted catalog has
an applicable selected installation and a user enables managed Memory, its
adapter checks each socket's remote TCP owner against the retained Windows
process handle before writing the HTTP request. Memory closes the adapter after
its operations drain, then stops the Job. An explicit manual embedding provider
keeps precedence. GPU inference and clean-machine checks are pending. The
latest [STATUS](../STATUS.md) records the manual D: CPU and cleanup evidence.

Run the owning checks from a fresh repository-local TEMP directory:

```powershell
$env:QT_QPA_PLATFORM='offscreen'
$env:OPENBLAS_NUM_THREADS='1'
$env:OMP_NUM_THREADS='1'
$env:TEMP=Join-Path (Get-Location) '.local/tmp-bootstrap-check-new'
$env:TMP=$env:TEMP
New-Item -ItemType Directory -Path $env:TEMP -ErrorAction Stop | Out-Null
.venv/Scripts/python.exe -m pytest tests/test_engine_environment.py tests/test_engine_bootstrap.py tests/test_engine_verify.py tests/test_engine_verify_data.py tests/test_engine_resources.py tests/test_engine_contract.py tests/test_engine_wheels.py tests/test_engine_process.py tests/test_engine_probe.py tests/test_engine_transaction_retry.py tests/test_engine_store.py -q -p no:cacheprovider --basetemp=.local/pytest-bootstrap-check-new
```

Run the Windows launch, model admission and standalone service fixtures in their
own session:

```powershell
.venv/Scripts/python.exe -B -m pytest tests/test_engine_bge_launch.py tests/test_engine_bge_model.py tests/test_memory_embedding_service.py -q -p no:cacheprovider --basetemp=.local/pytest-bge-startup-new
```
