# Managed environment contract prototype

Native catalog schema version 4 adds `contracts` to the flat pinned component
list. Existing versions 1, 2 and 3 retain their wire format and digest. The
[prototype catalog](../assets/managed-engines.json) uses version 4 to combine
sd.cpp with the [ComfyUI contract](../assets/managed-comfyui-candidate.json)
for portable CPython 3.13. Component URLs and the two embedded wheel license
URLs point to the public R2 mirror. The original grouped catalog is a
[version-2 compatibility fixture](../tests/fixtures/managed-engines-v2.json).

`EngineBootstrapContract` is immutable and bounded. Its strict snake-case wire
format rejects unknown fields, mutable nested records, duplicated identities and
unsafe Windows paths. It binds these records:

- `python`: CPython 3.11 (`cp311`) for BGE and legacy ComfyUI contracts, or
  CPython 3.13 (`cp313`) for ComfyUI. All use `win_amd64`, exact interpreter and
  stdlib/native identities, a declared environment strategy, and all Windows
  Python marker-environment values.
- `wheels`, `roots` and `bootstrap_seed`: exact distribution identities, source
  components, wheel names/tags, METADATA/WHEEL/RECORD hashes, Python requirements,
  active dependency edges and requested/provided extras. Pip is an explicit seed.
- `licenses`: named terms with pinned source-file identities.
- `model`: BAAI/bge-m3, bge-m3-d768, 768 dimensions, immutable revision and exact
  config/tokenizer/weight/index/shard identities. Every referenced component has
  that same commit. Sharded names, numbering, family and declared totals agree.
- `service`: source/interpreter identities, fixed loopback protocol and imports.
  ComfyUI also binds its main script, node requirements/files and portable bundled
  distributions. BGE declares its required runtime distributions and imports.

Referenced sources must match the exact selected engine/variant components.
Expected raw files use the same effective path as installation, including decoded
URL names and folder destinations, and match source size/hash. Archive descendants
retain separately declared identities. Contract content enters the manifest and
reviewed plan digests; contract terms enter license review. Legacy plans omit the
new field entirely, preserving their original digests and restart pointers.

Schema 4 also accepts two fixed BGE sources, `amika-resource:bge-service` and
`amika-resource:amika-license`. They bind the authored script and repository MIT
license to `service/bge.py` and `licenses/amika.txt` by size and SHA256. The
contract must bind both files and connect the service to those terms. The same
registered source bytes are available in the directory bundle. Setup reads the
license on its worker and displays the verified text with the reviewed plan.
Bundled bytes count toward installation space and are excluded from download
size. Source reads, byte publication and receipt inspection use the same pinned
resource identities. The shipped metadata still blocks managed activation.

Wheel license records can name an exact member using the effective wheel
destination followed by its member path. The accepted terms URL is the exact
wheel source. Each such record belongs to that distribution. Offline environment
admission checks its path, size and SHA256 against the wheel's RECORD-verified
inventory. The embedded Python license is checked against its pinned ZIP
member. Source terms served separately use ordinary immutable HTTPS artifacts.

The offline wheel verifier reads a selected artifact through retained native file
and ancestry handles. It streams source and member hashes, preflights the central
directory and expanded sizes, verifies exact RECORD coverage and rejects aliases,
links, scripts, malformed metadata and unexpected entries. Entry-point metadata is
inert; this verifier never installs or executes it. It evaluates Python, Windows,
marker and extras semantics with packaging 26.3 and requires the complete exact
wheel/bundled closure. Its pinned parsed-marker evaluator uses the declared target
directly; packaging's general evaluator performs host discovery even when given an
explicit environment. No global library patch or host subprocess is needed.
A failed close returns concrete cleanup owners; verification
cannot report success before those handles close.

The bounded requirement count now matches the wheel verifier's 1,024-entry limit.
Complete canonical requirement lists preserve repeated entries found in actual
release metadata; repeated semantic edges still resolve each identity once.
The exact source METADATA hash binds those repetitions. Other metadata-version,
dynamic-field and installation-layout support remains a separate catalog gate.

The standalone optional BGE service is authored Python with no `amika` imports.
It accepts an explicitly selected model directory, exact manifest SHA256 and
revision, admits the complete local inventory before loading, and holds pins until
actual work and encoder cleanup finish. Torch/Transformers imports are lazy,
offline and isolated from existing user caches/tokens. A fresh explicit runtime
cache is preserved after use; unproved recursive cleanup is not attempted. Its
loopback `/health` and `/embed` retain the reference model/vector protocol, a single
query-priority worker and bounded request/concurrency limits.

These checks cover semantic metadata, byte preflight and fake-model service
behavior. Supported CPython 3.13 ComfyUI contracts may use the managed launcher.
Setup still requires a real owned startup and cleanup before it commits a
selection. `MEMORY_BOOTSTRAP_UNAVAILABLE` still applies to BGE in the ordinary
plan. Existing immutable archive receipts are unchanged. A separate BGE
environment receipt must bind admitted inputs, relocations, generated files,
distribution inventory and isolated interpreter/import checks before publication.
The frozen application must never act as the interpreter for venv or pip.

The following prototype adds separate copy and runtime verification receipts,
fresh offline materialization, registered source export and owned interpreter
checks. It retains both bootstrap blockers and does not connect those stages to
managed selection/startup. See [offline environment bootstrap](managed-environment-bootstrap.md)
for its exact ownership and synthetic-verification limits.

Public PyPI availability metadata for the reference-requested Torch 2.10.0,
Transformers 5.22.0 and huggingface_hub 1.33.0 is recorded under
`.local/catalog-metadata-candidates-01/`. It is candidate metadata, not an approved
wheel closure, license review or artifact admission. No wheel, optional interpreter
or model bytes were acquired by that operation. Actual CPython distribution
selection, portable ComfyUI inspection, complete artifact/terms catalogs, immutable
BGE model metadata, offline bootstrap receipts, service export/startup and physical
inference remain separate work.

The pinned ComfyUI-GGUF node ZIP has a verified inventory of 16 files,
including its Apache-2.0 license and exact `requirements.txt` bytes. The pinned
ComfyUI portable archive contains CPython 3.13.14 x64 and SentencePiece 0.2.2.
The GGUF node candidate adds `gguf` 0.19.0 and `protobuf` 7.36.2. Both wheel
archives and their embedded terms passed byte admission, and the 12-package
node closure passed metadata checks for Windows 10 and 11 x64. The schema-4
candidate binds that closure, the reviewed PAP and bootstrap roots, and the
existing Qwen diffusion, VAE and ConvRot encoder files. The
[status record](../STATUS.md) tracks native Setup and real generation evidence.

The BGE CPU candidate in `.local/catalog-preparation-20261126-01/` binds 40
wheels, 102 embedded license and notice files, four pinned source files for
SentencePiece and Tokenizers, the embedded CPython license, the Amika license,
and BAAI's exact model card. The [pinned BAAI model card](https://huggingface.co/BAAI/bge-m3/blob/5617a9f61b028005a4858fdac845db406aefb181/README.md)
declares MIT. BAAI [added that declaration](https://huggingface.co/BAAI/bge-m3/commit/053722828b8a25df8a825be6938d58ab19f2c2f7)
while the advertised LFS identity of `pytorch_model.bin` stayed the same.
[The model author confirmed MIT applies to BGE-M3](https://github.com/FlagOpen/FlagEmbedding/issues/431#issuecomment-1920423671).
The model repository has no separate copyright/notice text. The FlagEmbedding
source-code license covers a different artifact. This candidate uses the model
author's declaration as scope evidence and retains the advertised hash as a
download pin. Model bytes, distribution notices and managed startup still need
acceptance before publishing a default catalog.

Run deterministic owning checks with a fresh repository-local TEMP and offscreen Qt:

```powershell
$env:QT_QPA_PLATFORM='offscreen'
$env:OPENBLAS_NUM_THREADS='1'
$env:OMP_NUM_THREADS='1'
$env:TEMP=Join-Path (Get-Location) '.local/tmp-semantic-check-new'
$env:TMP=$env:TEMP
New-Item -ItemType Directory -Path $env:TEMP -ErrorAction Stop | Out-Null
.venv/Scripts/python.exe -m pytest tests/test_engine_contract.py tests/test_engine_wheels.py tests/test_engine_catalog.py tests/test_memory_embedding_service.py tests/test_engine_manifest.py tests/test_engine_plan.py tests/test_engine_probe.py tests/test_engine_probe_cli.py -q -p no:cacheprovider --basetemp=.local/pytest-semantic-check-new
```

The service's standalone `--help` is available through the development interpreter.
Running real inference requires an admitted separate environment and explicit
model/cache selections; the source test result does not establish that deployment.
