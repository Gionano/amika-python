# Native evidence-backed memory

Memory is explicitly enabled in native chat and starts off. Opening chat does not
open memory files, instantiate its worker, import existing data, install a model,
or contact a provider. Enabling Memory opens only that chat's selected application
data directory. Voice remains independently optional.

Text-only replies do not create dialogue archives. An archive requires original
user input plus the exact successfully synthesized spoken sentences, with speech
tags removed, after consumed PCM, final pauses, native drain and stopped playback
ownership. Live packet/request/turn/speech/segment identities and the playback
clock generation are checked separately from the chat generation. The latest
`speech-playback.json` receipt remains a diagnostic and is not archival evidence.
Proactive and visual speech have assistant-only provenance. Private guidance and
visual descriptions cannot establish user facts.

The native version 2 store preserves immutable originals, revisions, memory
generations, facts, quotations, corrections, jobs, tombstones and optional vector
markers. Quotations must occur literally in their cited original speaker text;
offsets use UTF-16 units for compatibility. Questions, conditionals, reported
speech, assistant claims and unverified legacy data remain distinct from direct
user statements. A correction must explicitly support changing the same subject
and predicate. Older delayed extraction cannot restore a superseded fact.

Extraction defaults to a 120-second delay and bounded batches. Invalid evidence
fails durably until explicit retry. Native **Manage memory** shows originals,
facts and job status, with controls for processing due jobs, retrying failures and
rebuilding vectors. Optional embeddings are isolated from the core environment;
the current loopback adapter pins model, dimensions, immutable revision and a
sanitized provider fingerprint. Failures retain keyword retrieval.

One lookup supplies the surface and deep stages with separately bounded, attributed
untrusted context. Current conversation originals are deduplicated and recalled
older claims carry their newer corrections. Forgetting first retires old context,
then commits a revision-fenced generation and tombstones. A native preview shows
the reviewed deletion scope before confirmation. Old playback, queries, extraction,
embedding results and consumed reply context cannot publish after retirement.
Uncertain or failed cleanup retains actual owners and prevents replacement.

Legacy JSON import requires explicit file selection, validation and an exact
byte backup. It does not run automatically. Imported legacy facts remain
unverified and have no invented quotations. Clear memory fences remigration.
The import fixture uses a separate fresh store, preserving that clear fence.

Windows state readers and the writer use native exclusive admission with pinned
directory ancestry. Reparse nodes, hardlinks and uncertain file ownership are
refused. The admitted state file is updated under exclusive access with a durable
DPAPI CurrentUser authenticated old/new journal and commit proof, rather than
publication by file rename. Recovery checks the selected root and native state
identity, complete bytes, hashes, revisions and generations before keeping a
committed new state or restoring an owned uncommitted write. Unknown, corrupt or
replacement objects are preserved and reported.

Immutable originals, vector sidecars, selected-import backups and the initial
state receive authenticated identity records before their first content byte.
Orphan recovery and forgetting cleanup require those records, preserving unsigned
or replaced files. Explicit state/worker lock recovery removes only an unchanged
recorded owner that is verified dead; live and unknown owners remain preserved.
These storage mechanisms remain separate from speech acknowledgment and physical
device acceptance.

## Deterministic native fixture

Use fresh repository-local paths and one BLAS/OpenMP thread:

```powershell
$env:OPENBLAS_NUM_THREADS = '1'
$env:OMP_NUM_THREADS = '1'
$env:QT_QPA_PLATFORM = 'offscreen'
.\.venv\Scripts\python.exe -m pytest tests/test_memory_probe.py -q -o cache_dir=.local/pytest-memory-probe-cache-new --basetemp=.local/pytest-memory-probe-new
.\.venv\Scripts\python.exe -m amika --memory-probe --data-dir .local/memory-source-new --report .local/memory-source-new/report.json
.\dist\Amika\Amika.exe --memory-probe --data-dir .local/memory-frozen-new --report .local/memory-frozen-new/report.json
```

The probe uses actual native Qt chat/review controls, real provider adapters with
synthetic HTTP/Fish Audio transports, selected fixture JSON and owned PCM-consumption
fixtures. It controls due-job scheduling explicitly for reproducible reports.
It exercises lazy enablement, text-only admission, combined speech receipts,
literal evidence failure/retry, correction recall, keyword fallback, revision
previews, rebuild, explicit import and forgetting during pending playback/query.
Owning unit tests cover additional vector, crash/recovery, evidence and lifecycle
scenarios. Reports contain only fixed checks, counters and acceptance flags;
dialogue, quotations, provider URLs, credentials and imported private data are absent.
Invalid/reused paths are rejected before GUI initialization. Partial failures
produce a fixed code and still attempt started-owner cleanup.
The pending-query scenario prepares its native deletion preview before starting
the held lookup, then confirms while that provider request remains pending.
This keeps the adapter's bounded query deadline from completing fallback before
the tested forgetting action.

Three fresh native source reports are identical, with **20/20 checks** true:
**4 writer / 4 query embedding / 7 document embedding / 18 reply-stage requests**,
and **9 speech / 9 playback sessions**, all closed. Reports are retained in
`.local/memory-stable-source-0{7,8,9}/report.json`. The seven owning tests pass;
current test and frozen-build results belong in `STATUS.md`.

The resumed final verification passed all nine source/frozen fixture pairs with
exactly equal reports, including the memory probe's **20/20 checks**. The rebuilt
bundle matches **160 Amika modules** and **31 codec DLLs**; isolated frozen doctor
startup passed. The saved final serial suite reports **6,433 passed, 4 skipped**
across **170 files / twelve batches**. It was retained from the interrupted turn;
no source/test file has a newer modification time than that report. See the
completed memory milestone in [STATUS.md](../STATUS.md) for commands, reports and
the final executable identity.

These fixtures do
not establish physical speaker/microphone behavior, managed BGE installation,
complete persisted memory settings, full feature parity or clean Windows release
acceptance. Foto/PAP, complete managed setup and device/release gates remain separate.
