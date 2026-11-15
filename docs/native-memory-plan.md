# Native memory: behavioral audit and implementation scope

Date: 2026-11-15. The audit below used read-only source and regression references.
The resulting native core, evidence/retrieval, async jobs, playback integration
and opt-in controls are now implemented in Python. This document records their
contracts and remaining scope; it is not build, device or release acceptance.
Reference applications stayed read-only. Deterministic runtime/probe results and
the exact current build belong in [STATUS.md](../STATUS.md).

## Audited sources

All reference paths below are relative to `../my waipu/`, which remains read-only.

| Reference | Contract |
| --- | --- |
| `server/speechMemory.js`, `speechController.js`, `conversationSpeech.js` | Owned playback admission and combined spoken text |
| `server/conversationMemory.js` | One optional lookup shared by surface/deep generation |
| `server/memory/store.js` | Version 2 persistence, immutable events, locks, recovery |
| `server/memory/evidence.js` | Literal quotations, declarative evidence, corrections |
| `server/memory/retrieval.js`, `memoryManager.js` | Ranking, rendering, vectors, jobs, forgetting |
| `server/providers/adapters/localEmbedding.js`, `memoryEmbeddingRuntime.js` | Loopback embedding protocol and owned runtime lifecycle |
| `server/embedding/service.py`, `install_model.py` | Offline BGE service and explicit pinned installation |
| `server/tests/memorySpeechPlayback.test.js`, `conversationMemory.test.js`, `memoryCore.test.js`, `memoryApi.test.js`, `localEmbedding.test.js`, `memoryEmbeddingRuntime.test.js`, `memoryEmbeddingPython.test.js` | Acceptance scenarios to port to native interfaces |

## Implemented native integration

- `src/amika/memory/` now contains version 2 storage, evidence, retrieval, jobs,
  the async manager/runtime, conversation and speech admission. Existing
  `memoryWriter` and `memoryEmbedding` provider slots retain writer inheritance.
- `providers/adapters.py::LocalEmbedding` supplies loopback BGE,
  768-dimensional results, batches of eight, a 300 ms query limit, strict
  response cleanup and explicit provider/model/revision identity admission.
- `conversation/speech.py::SpeechSession` retains exact successfully synthesized
  text with request/segment/part/speech/turn identities. Archive admission also
  requires live playback identity, processed voice and pause frames, native drain,
  mute revision, stopped ownership, full synthesis and final cleanup.
- `StreamMailbox.audio_result()` remains usable by older playback fixtures;
  that success flag alone cannot establish memory. `memory/speech_memory.py`
  independently validates the live packet/evidence association.
- `ui/speech_playback.py` validates the owning clock/device before acknowledgment.
  Display history and the latest diagnostic receipt remain outside archival proof.
- `conversation/speech_evidence.py` writes only a bounded version 1 latest
  `speech-playback.json` receipt, without user/sentence text and with
  `memoryExtracted: false`. Keep its diagnostic contract distinct.
- Native speech IDs contain `:`. The speech adapter derives a deterministic safe
  event filename ID and preserves the original `speechId` as data.
- `coordinator.py`/`prompts.py` receive one shared recall at 2,000/3,600 UTF-16-unit
  budgets. `text_chat.py` captures the memory owner/generation before generation
  and playback and fences consumption/publication after memory changes. Disk and
  provider work run off Qt through `memory/runtime.py`.
- `ui/memory_control.py` starts Memory off and lazily opens the explicitly enabled
  data directory. Its native dialog reviews originals/facts/jobs, previews exact
  revision-fenced forgetting/clear scope, and exposes due processing, retry,
  rebuild and selected legacy import. It does not install BGE or persist complete
  advanced provider/memory setup.

## Persistence and compatibility

Preserve version 2 JSON fields and existing imported IDs. The reference layout
is `memory-v2/state.json`, `events/<safe-id>.json`, `legacy-backup.json`, and
`vectors-<uuid>.f32` under an explicitly selected application-data directory.
Construction and prompt preview must not inspect existing user state.

- State: revision, UUID generation, createdAt/lastSeen, profile, eventIds, facts,
  episodes, jobs, tombstones, sequence, migrationComplete, legacyHash,
  purgeLegacy, and optional vector marker.
- Original event: id, sessionId, turnId, speechId, timestamp, sequence, origin,
  userText, assistantText. Events are immutable; identical replays are
  idempotent and conflicting payloads fail.
- Facts retain origin/status, subject/predicate/value/text, category, sourceIds,
  quotations, timestamps, correction and conflict links. Manual and legacy
  records retain their distinct provenance; legacy facts/episodes have no
  invented quotations.
- Quote `start`/`end` offsets, and bounds that use JavaScript string length,
  require UTF-16 compatibility. Include non-BMP text in round-trip fixtures.
- Vectors are normalized, row-major, little-endian float32. Their marker retains
  file, SHA-256, model, dimensions, embeddingRevision, providerFingerprint, and
  per-item id/parentId/text hash. Reject wrong lengths, nonfinite/zero vectors,
  mismatched hashes, and unsafe paths. Local BGE remains 768-dimensional.

The Windows store uses bounded native readers and an exclusive state writer,
with pinned directory ancestry and refusal of reparse nodes, hardlinks and
uncertain ownership. State publication updates the admitted file under exclusive
access; it does not rely on replacing a file by rename.

Before changing state, the store durably records a DPAPI CurrentUser authenticated
`state.txn` containing the complete old/new state bytes, their hashes, revisions,
generations, root/file identity and an expected commit proof. After the complete
new state is flushed, `state.commit` authenticates that publication. Recovery
admits only the matching authenticated transaction and file identity: an
uncommitted owned partial write returns to its old state, and a complete matching
commit preserves the new state. Unknown, corrupt or replacement journal/state
objects are preserved and reported, rather than adopted or overwritten.

Immutable originals, vector sidecars, selected-import backups and the initial
state carry DPAPI authenticated `.owner` records. The new file's native identity,
relative path, selected root identity and intended SHA-256 are authenticated
before its first content byte. Orphan recovery and tombstone cleanup require this
ownership; unrelated, unsigned or replaced files survive. Originals publish before
their state/jobs, so an owned complete orphan can recover without duplication.

State and worker locks retain exact ownership. Explicit `recover_lock()` and
`recover_worker_lock()` verify a recorded writer is dead, serialize recovery,
recheck it and remove only the unchanged owned lock. A live or unverifiable owner
is preserved and returns a busy/unknown error; normal startup does not force
reclaim it. Failed native cleanup remains retained and blocks replacement.

Import must be explicitly selected, validated, and backed up byte-for-byte.
Do not copy the reference's automatic `memory.json` migration. Preserve legacy
profile/facts/episodes as unverified data and prevent remigration after clear.

## Admission, evidence, and forgetting

Archive one combined event only after complete synthesis and owned playback,
including pauses, are acknowledged. Store successfully synthesized spoken
sentences with speech tags removed, not unfinished display text. A completed
surface may survive deep generation failure. Text-only output, failed partial
synthesis, cancellation, timeout, disconnection, or unverified drain cannot
establish memory. Proactive/vision events archive assistant speech only; private
instructions must never become user dialogue. Memory storage failures must not
break audio release.

Validate bounded JSON writer output against original events. Every meaningful
quotation must occur literally in its cited speaker text; cited source IDs must
match the quotations. User facts need declarative self-disclosure. Questions,
conditionals, reported speech, assistant assertions, and visual/proactive
observations cannot establish them. Preserve uncertainty and attribution.

Supersession requires an explicit newer correction of the same subject and
predicate. Equal timestamps require original sequence ordering.
`supersedesSourceIds` handles corrections within one delayed batch before fact
IDs exist. Additive likes coexist; incompatible singleton claims remain
uncertain. Late older extraction cannot revive a corrected fact.

Deletion/clear must check the expected revision, persist a new generation and
tombstones before physical cleanup, cascade through supporting originals and
dependent facts/episodes/jobs/vectors, abort old work, and clear retrieval cache.
Keep unrelated records/vectors. Old playback contexts, extraction, embeddings,
lookup results, and rendered bundles must fail their generation fence. Retire
native turns that already consumed obsolete memory context. A corrupt
rebuildable index must never prevent forgetting source dialogue.

## Retrieval and durable jobs

- Normalize/tokenize Unicode, rank with BM25 and optional cosine similarity,
  and combine rankings using reciprocal-rank fusion. Anchor short recall to
  substantial recent user speech, not assistant assertions/private cues.
- Exclude originals already present in current history. Follow supersession
  chains; matching an old original must also carry its newer correction.
- Retrieve once for surface/deep, render at 2,000/3,600-character budgets, and
  include complete quotation packets or omit them. Preserve original speech,
  attribution, uncertainty, and unverified legacy labels.
- Embedding failure retains keyword results. Fence query cache/publication and
  rendering by memory generation and provider/model/immutable-revision identity.
  Reference cache bounds are 128 entries and 30 minutes.
- Persist queued/running/retry/complete/failed jobs and attempts. Extraction
  defaults to a 120-second delay and batches eight events. Embedding chunks
  retain original archives and are submitted in batches of eight.
- One owned worker processes jobs; recover crashed running jobs conservatively.
  Transient retry delays are 60/300/1,200 seconds. Invalid evidence fails durably
  until explicit retry. Rebuild is explicit and exclusive.

Cancellation must retain actual response/task/process owners until cleanup is
confirmed. Do not copy timeout races or runtime stop logic that releases an
owner before confirmed exit. Optional BGE stays isolated from the core Python
environment; its service may retain its loopback API. Normal startup downloads
nothing. Managed installation needs a separate CPython runtime, verified pinned
weights/receipts, explicit setup, and owned-process cleanup.

## Current deliverable and remaining gates

The current deliverable includes archive admission, evidence extraction,
keyword/vector recall, revision-fenced forgetting, status, retry, rebuild and
explicit import through native commands and controls. Its owning tests and native
probe use deterministic writers, embeddings and playback. Final source/frozen
equality and bundle/doctor results must be recorded from the current code in
`STATUS.md`; they cannot be inferred from this implementation inventory.

Managed BGE installation/recovery, fully persisted memory/provider forms, optional
engine license/download review, physical playback and clean Windows release
acceptance remain separate work. Normal startup downloads nothing and does not
silently import an existing installation. The original BGE service and installer
remain read-only references until their explicit managed-runtime milestone.

| Implemented area | Source ownership |
| --- | --- |
| Storage agent | `src/amika/memory/store.py`, `errors.py`; storage/import/vector-format tests |
| Evidence/retrieval agent | `evidence.py`, `retrieval.py`; quote/correction/ranking/budget tests |
| Async manager agent | `memory_manager.py`, `jobs.py`, `conversation_memory.py`, `speech_memory.py`; job/deletion/cancellation tests |
| Parent integration | Conversation/speech/prompts/native controls, provider identity/cleanup changes, package integration, docs/STATUS/parity and full verification |

Shared transaction/snapshot, immutable-event, validated-fact, retrieval-bundle and
cancellation/cleanup-owner contracts connect these implemented areas. Further
work must preserve their ownership and keep the reference tree read-only.

Deterministic acceptance must cover:

1. Combined acknowledged surface/deep speech; surviving surface after deep
   failure; no text-only, failed-synthesis, forged-identity, or unverified-drain
   archive; storage failure leaves playback release functional.
2. Exact quotations, non-BMP UTF-16 offsets, question/conditional/reported-speech
   rejection, additive versus singleton conflicts, same-time and same-batch
   corrections, and late older extraction.
3. Explicit import and exact backup; preserved corrupt storage; idempotency,
   safe paths, orphan/crash recovery, exclusive processing, durable retries.
4. One shared recall, complete budgeted packets, history deduplication, newer
   corrections, semantic paraphrases, keyword fallback, and immutable provider
   revision changes.
5. Forgetting during playback/extraction/query, stale prompt/turn cancellation,
   tombstone recovery, unrelated-vector retention, corrupt-vector deletion and
   explicit rebuild, and no late cache/provider admission after cancellation.

Use isolated repository `.local` paths. Automated checks must not contact saved
real providers, install models, or inspect existing user state. Record fixture,
physical-device, frozen-build, and clean-install evidence separately.
