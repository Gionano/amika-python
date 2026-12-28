# Managed ComfyUI and BGE catalog requirements

This is a feasibility audit, not an approved download catalog or installation
result. No optional runtime, wheel, model or device was downloaded or run. The
reference repository was read only. Artifact hashes below identify existing
local evidence; none are proposed hashes for missing downloads.

The [current prototype](native-managed-engines.md) uses a schema-4 R2 catalog
for sd.cpp and ComfyUI. BGE still lacks a default installable catalog.
The observations below describe the earlier migration audit.

## Observed readiness gap

Before bootstrap guards, [`engine_plan.py`](../src/amika/setup/engine_plan.py)
`_role_blockers` at lines 75-93 checked only that a required component had each
role. Four inert text artifacts labeled `interpreter`, `package`, `embedding` and
`service` made BGE report `ready=True` and pass `admit_plan`. Adding one inert
`package` artifact to the complete reference ComfyUI metadata removed its
dependency blocker and also passed admission. The fixture used actual repository
`LICENSE` bytes, 1,107 bytes, SHA256
`3062795816e5945129074c7242879fef938602a841498767ec041f125e8af2df`.

The exact pre-guard source hashes and observations are preserved in
[`.local/catalog-role-audit-01/report.json`](../.local/catalog-role-audit-01/report.json).
This was metadata-only verification with synthetic hardware. No installer was
called. The shipped default catalog itself remained blocked for both engines.

[`engine_install.py`](../src/amika/setup/engine_install.py) `archive_kind`,
`install` and `_publish` only download, extract `.zip`/`.7z`, copy verified files
and publish receipts. A `.whl` is currently copied as a raw artifact. There is no
venv, ensurepip, dependency installation, import inventory or offline model
readiness stage. Neither a role, a file extension, nor a receipt of copied wheel
bytes proves an installed dependency closure.

The immediate remedy is unconditional `COMFYUI_BOOTSTRAP_UNAVAILABLE` and
`MEMORY_BOOTSTRAP_UNAVAILABLE` blockers until semantic catalog and bootstrap
contracts exist. Missing-role diagnostics remain useful. The planner now rejects
role-complete inert catalogs before disk, download or extraction work, including
stored plans whose blockers were removed and digest recomputed. Native controls
explain the unavailable environment setup in English and Indonesian.

The version-4 metadata contract and offline wheel verifier are now implemented;
their boundaries are recorded in [managed catalog contracts](managed-catalog-contracts.md).
The version-2 catalog used for this audit remains available as a test fixture.
Metadata validation and the standalone fake-model service do not establish an
installed environment or an approved artifact catalog.

## Reference contracts and missing metadata

| Engine | Existing evidence | Required addition |
| --- | --- | --- |
| ComfyUI | `../my waipu/setup/manifest.json` pins portable v0.42.1 and GGUF-node commit `373048b8403a7820620065210a691263d4da0a61`, their archive sizes/hashes, model files and licenses. `setup/install.js:351` runs portable embedded Python with `-s -m pip install -r requirements.txt`, optionally `-c constraints`. | Inspect only an explicitly acquired, hash-admitted portable/node archive. Record embedded CPython version/ABI/architecture, bundled distribution inventory, the exact node requirements file hash, compatible locked dependency closure, every wheel URL/size/SHA256/tag/license, and an offline installation contract. The reference checkout contains no GGUF-node requirements tree or complete wheel catalog; package names cannot be inferred from the node archive URL. |
| BGE Python | `../my waipu/setup/memorySetup.js:89` discovers system `py`/`python`; line 160 creates a venv. This bootstrap cannot satisfy a clean Windows machine without system Python. | Supply a separately managed, pinned Windows x64 CPython 3.11 distribution with an admitted interpreter, stdlib, native DLLs and working venv/ensurepip or a separately specified offline bootstrap. Record source, release/commit, archive size/SHA256, licenses, expected interpreter path/version/ABI and extraction layout. An official embeddable ZIP is not an assumed drop-in full venv/pip distribution. `Amika.exe` is never the bootstrap interpreter. |
| BGE packages | `memorySetup.js:164` requests `torch==2.10.0` from CPU/cu128 indexes, then `transformers==5.22.0`, `huggingface_hub==1.33.0`, range-pinned safetensors and sentencepiece. These are reference requests, not verified wheel availability. | Resolve and admit exact versions and complete transitive wheels for each CPython/Windows/CPU or CUDA target. Include ensurepip/bootstrap seeds and every native dependency. Replace ranges and index discovery with exact file metadata. Review immutable license terms; the reference memory-license links use moving `main` branches. |
| BGE model | `../my waipu/server/embedding/install_model.py:39` discovers `BAAI/bge-m3` from `main`, then pins the returned commit and records source/blob hashes. | Choose an immutable official revision before user download review. Pin SHA256 and size for `config.json`, `tokenizer.json`, `tokenizer_config.json`, needed optional tokenizer assets and supported weights. For sharded weights admit the index, every referenced shard and its exact bounded map; no dynamic snapshot discovery at installation/startup. |
| BGE service | `../my waipu/server/embedding/service.py:46` loads Torch/Transformers with local files only, disables remote code and telemetry, and exposes loopback `/health` and `/embed`. Lines 228 onward define CLI model-dir/device/host/port/revision. | Supply an Amika-authored Python service in this repository with a pinned installed source identity. Preserve `BAAI/bge-m3`, `bge-m3-d768`, 768-dimensional normalized vectors, immutable revision and CPU/CUDA behavior. Bind service admission to the interpreter, wheel closure, model revision and exact files. The current Python adapter in [`providers/adapters.py`](../src/amika/providers/adapters.py), `LocalEmbedding`, already validates that protocol. |

ComfyUI runtime readiness also requires its managed interpreter/main script,
supported launch flags and loopback `/system_stats` startup acknowledgment
(`../my waipu/server/selfie/comfyuiManagedProcess.js:338`, `:403`, `:449`). The
existing archive metadata does not establish those physical runtime checks.

## Native representation and next implementation

Native schema version 3 in
[`engine_manifest.py`](../src/amika/setup/engine_manifest.py) can represent flat
pinned artifacts with `engines=["comfyui"]` or `["bge"]`, exact destinations,
licenses, roles and CPU/cu128 conditions. It cannot express interpreter identity,
dependency edges/markers, wheel tags, installation actions, model shard maps or
expected import/runtime capabilities. Unknown fields are rejected. Add a
versioned semantic contract deliberately rather than encode it in arbitrary
`kind` strings or infer it from file extensions.

1. Add a contract schema and planner validation before adding usable catalogs.
   Bind the contract digest to the plan, license review and final receipt. Require
   exact interpreter and service identities, wheel names/versions/tags and full
   closure, model revision/files/index, owned destinations and expected startup
   checks. Preserve v1/v2 compatibility and treat flat v3 byte catalogs as
   insufficient bootstrap contracts.
2. Acquire metadata in a separate explicit catalog-preparation operation inside
   repository `.local`. Read the pinned ComfyUI/node archive requirements and
   portable inventory; select the separate CPython distribution and immutable BGE
   revision; verify complete wheel metadata, source hashes and licenses. Save
   provenance and review before publishing catalog data. Do not invent missing
   hashes or resolve wheels/models during normal installation.
3. Extend installation with retained owned-process stages. Stage a separate
   optional environment; use only its admitted interpreter and pinned bootstrap
   tools. Run pip with an exact hash lock, `--isolated`, `--no-index`,
   `--find-links` pointing only at admitted wheels, `--require-hashes` and
   `--only-binary=:all:`. Prohibit sdists, VCS/editable/local requirements,
   ambient pip configuration, provider credentials and undeclared downloads.
   ComfyUI upgrades must account for changes to its bundled packages and native
   DLLs; preserve the previously selected installation until verification passes.
4. Publish a semantic bootstrap receipt only after bounded isolated checks prove
   interpreter version/ABI/x64, installed distribution closure, imports and exact
   final file ownership. Distinguish downloaded bytes, bootstrapped environment,
   service startup and physical inference acceptance. Preserve receipts/recovery
   after interruption and retain installation pins until command-tree cleanup.
5. Add inert regressions for arbitrary role blobs, wrong ABI/wheel tags, missing
   transitive dependencies, moving model revisions, incomplete shard maps,
   unexpected pip writes/network and cancelled cleanup. Real optional inference,
   clean-machine installation and CUDA/device acceptance remain separate gates.
